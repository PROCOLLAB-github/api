from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.db.models.fields.json import KeyTextTransform
from django.shortcuts import get_object_or_404
from partner_programs.permissions import active_programs
from django.utils import timezone
from drf_yasg.utils import swagger_auto_schema
from rest_framework import generics, permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.serializers import EmptySerializer, SetLikedSerializer, SetViewedSerializer
from core.services import add_view, set_like
from core.throttling import PostOnlyScopedRateThrottle
from core.utils import build_xlsx_download_response
from partner_programs.models import (
    PartnerProgram,
    PartnerProgramProject,
    PartnerProgramUserProfile,
)
from partner_programs.pagination import (
    PartnerProgramPagination,
    ProjectAnalyticsAttentionPagination,
)
from partner_programs.permissions import (
    IsAdminOrManagerOfProgram,
    IsAdminOrManagerOrExpertOfProgram,
    IsProjectLeader,
)
from partner_programs.selectors import get_current_project_application
from partner_programs.serializers import (
    PartnerProgramDataSchemaSerializer,
    PartnerProgramFieldSerializer,
    PartnerProgramForMemberSerializer,
    PartnerProgramForUnregisteredUserSerializer,
    PartnerProgramListSerializer,
    PartnerProgramNewUserSerializer,
    PartnerProgramProjectApplySerializer,
    PartnerProgramUserSerializer,
    ProgramProjectFilterRequestSerializer,
)
from partner_programs.services import (
    ProgramProjectAlreadyApplied,
    ProgramProjectFilterError,
    ProgramRegistrationError,
    apply_project_to_program,
    build_program_project_scores_export_file,
    build_program_projects_export_file,
    create_user_and_register_to_program,
    get_filterable_program_fields,
    get_filtered_program_project_links,
    register_user_to_program,
    require_can_apply_project_to_program,
)
from partner_programs.project_form_policy import project_sections, visible_project_fields
from partner_programs.serializers import PartnerProgramFieldValueUpdateSerializer
from partner_programs.services.project_fields import (
    get_program_link,
    program_link_fields,
    require_link_leader,
    resolve_legacy_program_link,
    submit_program_project,
    update_program_link_fields,
)
from partner_programs.serializers.project_case_drilldown import (
    ProjectCaseListQuerySerializer,
    ProjectCaseQuerySerializer,
    ProjectCaseRowSerializer,
    case_analytics_requested,
)
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import is_evaluation_manager
from partner_programs.services.program_launch import can_create
from partner_programs.services.exports import case_projects_download
from partner_programs.services.project_case_analytics import build_project_case_analytics
from partner_programs.services.project_case_drilldown import (
    case_list_metadata,
    case_project_rows,
)
from projects.models import Project
from projects.serializers import ProjectListSerializer

User = get_user_model()


class PartnerProgramList(generics.ListCreateAPIView):
    queryset = PartnerProgram.objects.filter(draft=False)
    serializer_class = PartnerProgramListSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = PartnerProgramPagination

    @transaction.atomic
    def perform_create(self, serializer):
        actor = self.request.user
        if not can_create(actor):
            raise PermissionDenied("У вас нет права создавать программы.")
        program = serializer.save(draft=True, launch_managed=True, created_by=actor)
        program.managers.add(actor)

    def get_queryset(self):
        base_qs = active_programs(super().get_queryset()).annotate(
            published_registration_mode=KeyTextTransform("mode", "registration_config__published")
        )
        participating_flag = self.request.query_params.get("participating")
        if not participating_flag:
            qs = base_qs
        elif not self.request.user.is_authenticated:
            qs = PartnerProgram.objects.none()
        else:
            now = timezone.now()
            qs = base_qs.filter(
                partner_program_profiles__user=self.request.user,
                datetime_finished__gte=now,
            ).distinct()

        search = self.request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(name__icontains=search)
        qs = qs.order_by("-datetime_created", "-pk")

        user = self.request.user
        if not user.is_authenticated:
            return qs

        member_qs = PartnerProgramUserProfile.objects.filter(
            partner_program=OuterRef("pk"),
            user=user,
        )
        return qs.annotate(is_user_member=Exists(member_qs))


class PartnerProgramDetail(generics.RetrieveAPIView):
    queryset = PartnerProgram.objects.prefetch_related(
        "materials",
        "managers",
        "courses",
    ).annotate(
        published_registration_mode=KeyTextTransform("mode", "registration_config__published")
    )
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    serializer_class = PartnerProgramForUnregisteredUserSerializer

    def get_queryset(self):
        return active_programs(super().get_queryset())

    def get(self, request, *args, **kwargs):
        program = self.get_object()
        program_user_profile = None
        if request.user.is_authenticated:
            program_user_profile = (
                PartnerProgramUserProfile.objects.filter(
                    partner_program=program,
                    user=request.user,
                )
                .only("id", "welcome_acknowledged_at")
                .first()
            )
        is_user_member = program_user_profile is not None
        can_manage = is_evaluation_manager(request.user, program)
        can_manage_launch = program.launch_managed and can_manage
        solution_mode = program.solution_storage_mode == "solution"
        if solution_mode:
            from partner_programs.services.publishing import publish_program_if_due

            publish_program_if_due(program)
        current_project_application = None
        if is_user_member and not solution_mode:
            current_project_application = get_current_project_application(
                program_id=program.pk,
                user_id=request.user.pk,
            )
        serializer_class = (
            PartnerProgramForMemberSerializer
            if is_user_member or can_manage_launch
            else PartnerProgramForUnregisteredUserSerializer
        )
        serializer = serializer_class(
            program,
            context={
                "request": request,
                "user": request.user,
                "program_user_profile": program_user_profile,
            },
        )
        data = serializer.data
        for field in ("mobile_cover_image_address", "image_framing", "landing_url"):
            value = getattr(program, field)
            if program.launch_managed or value:
                data[field] = value
        if program.launch_managed:
            data.update(
                description=program.description,
                is_user_manager=can_manage_launch,
            )
        # Older programs also use the management header. Keep the public
        # membership and news permissions independent of the management grant.
        if program.launch_managed or can_manage:
            data.update(
                draft=program.draft,
                program_format=program.program_format,
                is_competitive=program.is_competitive,
                datetime_started=program.datetime_started,
                datetime_finished=program.datetime_finished,
            )
        data["can_manage_program"] = can_manage
        data["is_user_member"] = is_user_member
        data["current_project_application"] = current_project_application
        if program.publish_projects_after_finish:
            from partner_programs.published_projects_api import published_projects_available

            data["published_projects_available"] = published_projects_available(program)
        if solution_mode:
            from partner_programs.solution_api import context_data

            data["solution_storage_mode"] = program.solution_storage_mode

            if request.user.is_authenticated and is_user_member:
                solution = context_data(program, request.user)
                data["solution_action_available"] = solution["can_create"]
                data["solution_action_blocked_reason"] = solution["blocked_reason"]
        data["is_user_expert"] = bool(
            request.user.is_authenticated
            and program.experts.filter(user_id=request.user.pk).exists()
        )
        if (
            request.user.is_authenticated
            and request.user.is_active
            and request.user.email
            and not data["is_user_expert"]
        ):
            from project_rates.workspace import pending_expert_invitations

            invitation = (
                pending_expert_invitations(request.user.email)
                .filter(partner_program=program)
                .values_list("pk", flat=True)
                .first()
            )
            if invitation is not None:
                data["pending_expert_invitation_id"] = invitation
        if request.user.is_authenticated and not (
            program.launch_managed and program.draft
        ):
            add_view(program, request.user)
        return Response(data, status=status.HTTP_200_OK)


class PartnerProgramWelcomeAcknowledgement(APIView):
    """Идемпотентно фиксирует приветствие для текущего участника программы."""

    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        program_user_profile = get_object_or_404(
            PartnerProgramUserProfile,
            partner_program_id=pk,
            user=request.user,
        )
        if program_user_profile.welcome_acknowledged_at is None:
            PartnerProgramUserProfile.objects.filter(
                pk=program_user_profile.pk,
                welcome_acknowledged_at__isnull=True,
            ).update(welcome_acknowledged_at=timezone.now())
            program_user_profile.refresh_from_db(fields=["welcome_acknowledged_at"])

        return Response(
            {"welcome_acknowledged_at": program_user_profile.welcome_acknowledged_at},
            status=status.HTTP_200_OK,
        )


class PartnerProgramProjectApplyView(GenericAPIView):
    """
    Создание проекта в рамках программы (подать проект).
    Проект создаётся как непубличный черновик.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = PartnerProgramProjectApplySerializer
    queryset = PartnerProgram.objects.all()

    def get(self, request, pk, *args, **kwargs):
        program = self.get_object()
        require_can_apply_project_to_program(program=program, user=request.user)

        fields_qs = visible_project_fields(program)
        return Response(
            {
                "program_id": program.id,
                "can_submit": program.is_project_submission_open(),
                "submission_deadline": program.get_project_submission_deadline(),
                "sections": project_sections(program),
                "program_fields": PartnerProgramFieldSerializer(
                    fields_qs, many=True
                ).data,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, pk, *args, **kwargs):
        program = self.get_object()
        try:
            result = apply_project_to_program(
                program=program,
                user=request.user,
                data=request.data,
                serializer_class=self.get_serializer_class(),
            )
        except ProgramProjectAlreadyApplied as exc:
            return Response(
                {
                    "detail": "Проект уже подан в эту программу.",
                    "project_id": exc.program_link.project_id,
                    "program_link_id": exc.program_link.id,
                    "submitted": exc.program_link.submitted,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "project_id": result.project.id,
                "program_link_id": result.program_link.id,
            },
            status=status.HTTP_201_CREATED,
        )


class PartnerProgramCreateUserAndRegister(generics.GenericAPIView):
    """
    Create new user and register him to program and save additional data.
    If a user with such an email already exists in the system, then his profile
    remains the same, but he registers in the program with the specified data.
    """

    permission_classes = [AllowAny]
    serializer_class = PartnerProgramNewUserSerializer
    queryset = PartnerProgram.objects.all()
    throttle_classes = [PostOnlyScopedRateThrottle]
    throttle_scope = "program_register_new"

    def post(self, request, *args, **kwargs):
        data = request.data
        # tilda cringe
        if data.get("test") == "test":
            return Response(status=status.HTTP_200_OK)

        program = self.get_object()
        try:
            create_user_and_register_to_program(
                program=program,
                data=data,
            )
        except ProgramRegistrationError as exc:
            return Response(
                data={"detail": exc.detail},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(status=status.HTTP_201_CREATED)

    def get(self, request, *args, **kwargs):
        return Response(status=status.HTTP_200_OK)


class PartnerProgramRegister(generics.GenericAPIView):
    """
    Register user to program and save additional program data
    """

    queryset = PartnerProgram.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = PartnerProgramUserSerializer

    def post(self, request, *args, **kwargs):
        program = self.get_object()
        try:
            register_user_to_program(
                program=program,
                user=request.user,
                data=request.data,
            )
        except ProgramRegistrationError as exc:
            return Response(
                data={"detail": exc.detail},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_201_CREATED)


class PartnerProgramSetViewed(generics.GenericAPIView):
    queryset = PartnerProgram.objects.none()
    serializer_class = SetViewedSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        try:
            program = self.get_object()
            add_view(program, request.user)
            return Response(status=status.HTTP_200_OK)
        except PartnerProgram.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)


class PartnerProgramSetLiked(generics.CreateAPIView):
    queryset = PartnerProgram.objects.none()
    serializer_class = SetLikedSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        try:
            program = self.get_object()
            set_like(program, request.user, request.data.get("is_liked"))
            return Response(status=status.HTTP_200_OK)
        except PartnerProgram.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)


class PartnerProgramDataSchema(generics.RetrieveAPIView):
    queryset = PartnerProgram.objects.all()
    serializer_class = PartnerProgramDataSchemaSerializer
    permission_classes = [permissions.IsAuthenticated]


class PartnerProgramFieldValueBulkUpdateView(APIView):
    """Backward-compatible write facade for projects with exactly one program link."""

    permission_classes = [IsAuthenticated]
    serializer_class = PartnerProgramFieldValueUpdateSerializer

    @swagger_auto_schema(request_body=PartnerProgramFieldValueUpdateSerializer(many=True))
    def put(self, request, project_id, *args, **kwargs):
        link_id = resolve_legacy_program_link(project_id, request.user)
        update_program_link_fields(link_id, request.user, request.data)
        return Response({"detail": "Значения успешно обновлены"})


class PartnerProgramProjectFieldsView(APIView):
    """Canonical read/partial PUT contract scoped to one program-project link."""

    permission_classes = [IsAuthenticated]

    def get(self, request, pk, *args, **kwargs):
        return Response(program_link_fields(pk, request.user))

    @swagger_auto_schema(request_body=PartnerProgramFieldValueUpdateSerializer(many=True))
    def put(self, request, pk, *args, **kwargs):
        update_program_link_fields(pk, request.user, request.data)
        return Response({"detail": "Значения успешно обновлены"})


class PartnerProgramProjectSubmitView(GenericAPIView):
    """Submit the URL link atomically, keeping the existing leader-only contract."""

    permission_classes = [IsAuthenticated, IsProjectLeader]
    serializer_class = EmptySerializer
    queryset = PartnerProgramProject.objects.all()

    def post(self, request, pk, *args, **kwargs):
        # An old production tab sends the last project PUT *after* this POST.
        # Reject it before freezing the link. The web origin only identifies the
        # affected client, never grants access. Other API clients keep their URL.
        if not kwargs.get("saved_project") and (
            request.headers.get("Origin") == "https://app.procollab.ru"
            or request.headers.get("Referer", "").startswith("https://app.procollab.ru/")
        ):
            require_link_leader(get_program_link(pk), request.user)
            return Response(
                {
                    "code": "project_editor_update_required",
                    "detail": (
                        "Проект не сдан. Сохраните черновик, обновите страницу "
                        "и повторите сдачу."
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )
        submit_program_project(pk, request.user)
        return Response({"detail": "Проект успешно сдан на проверку."})


class ProgramFiltersAPIView(APIView):
    permission_classes = [IsAuthenticated, IsAdminOrManagerOrExpertOfProgram]

    def get(self, request, pk):
        program = get_object_or_404(PartnerProgram, pk=pk)
        fields = get_filterable_program_fields(program)
        serializer = PartnerProgramFieldSerializer(fields, many=True)
        return Response(serializer.data)


class ProgramProjectFilterAPIView(GenericAPIView):
    serializer_class = ProgramProjectFilterRequestSerializer
    permission_classes = [IsAuthenticated, IsAdminOrManagerOfProgram]
    pagination_class = PartnerProgramPagination
    queryset = PartnerProgram.objects.none()

    def post(self, request, pk):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        program = get_object_or_404(PartnerProgram, pk=pk)
        filters = data.get("filters", {})
        try:
            qs = get_filtered_program_project_links(program=program, filters=filters)
        except ProgramProjectFilterError as exc:
            return Response(exc.detail, status=status.HTTP_400_BAD_REQUEST)

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(qs, request, view=self)
        projects = [pp.project for pp in page]
        serializer_out = ProjectListSerializer(
            projects, many=True, context={"request": request}
        )
        return paginator.get_paginated_response(serializer_out.data)


class PartnerProgramProjectsAPIView(generics.ListAPIView):
    """
    Список всех проектов участников конкретной партнёрской программы.
    Доступ разрешён только менеджерам и администраторам программы.
    """

    serializer_class = ProjectListSerializer
    permission_classes = [IsAuthenticated, IsAdminOrManagerOfProgram]
    pagination_class = PartnerProgramPagination

    def list(self, request, *args, **kwargs):
        if not case_analytics_requested(request.query_params):
            return super().list(request, *args, **kwargs)

        program = get_object_or_404(PartnerProgram, pk=self.kwargs["pk"])
        field = get_program_case_field(program)
        can_view_evaluation = is_evaluation_manager(request.user, program)
        if "evaluation" in request.query_params and not can_view_evaluation:
            raise PermissionDenied("У вас нет доступа к проектам этой программы.")
        query = ProjectCaseListQuerySerializer(
            data=request.query_params,
            context={
                "case_options": field.get_options_list() if field else [],
                "submission_applicable": program.is_competitive,
            },
        )
        query.is_valid(raise_exception=True)
        selection = query.validated_data
        rows = case_project_rows(
            program, field=field, selection=selection, include_status=can_view_evaluation
        )
        paginator = ProjectAnalyticsAttentionPagination(selection)
        page = paginator.paginate_queryset(rows, request, view=self)
        response = paginator.get_paginated_response(
            ProjectCaseRowSerializer(page, many=True).data
        )
        cases = build_project_case_analytics(program, field=field)
        response.data.update(case_list_metadata(cases, selection))
        return response

    def get_queryset(self):
        if "pk" not in self.kwargs:
            return Project.objects.none()

        program = get_object_or_404(PartnerProgram, pk=self.kwargs["pk"])
        return Project.objects.filter(program_links__partner_program=program).distinct()


class PartnerProgramExportRatesAPIView(APIView):
    """Возвращает Excel-файл с оценками проектов программы."""

    permission_classes = [IsAdminOrManagerOfProgram]

    def get(self, request, pk: int):
        try:
            program = PartnerProgram.objects.get(pk=pk)
        except PartnerProgram.DoesNotExist:
            return Response(
                {"detail": "Программа не найдена."}, status=status.HTTP_404_NOT_FOUND
            )

        user = request.user
        if not (
            getattr(user, "is_staff", False)
            or getattr(user, "is_superuser", False)
            or program.is_manager(user)
        ):
            return Response(
                {"detail": "Недостаточно прав."}, status=status.HTTP_403_FORBIDDEN
            )

        export_file = build_program_project_scores_export_file(program=program)
        return build_xlsx_download_response(
            export_file.binary_data,
            base_name=export_file.base_name,
        )


class PartnerProgramExportProjectsAPIView(APIView):
    """Возвращает Excel-файл со всеми проектами программы."""

    permission_classes = [IsAdminOrManagerOfProgram]

    def _get_program(self, pk: int) -> PartnerProgram | None:
        try:
            return PartnerProgram.objects.get(pk=pk)
        except PartnerProgram.DoesNotExist:
            return None

    def _has_access(self, user, program: PartnerProgram) -> bool:
        return bool(
            getattr(user, "is_staff", False)
            or getattr(user, "is_superuser", False)
            or program.is_manager(user)
        )

    def get(self, request, pk: int):
        program = self._get_program(pk)
        if not program:
            return Response(
                {"detail": "Программа не найдена."}, status=status.HTTP_404_NOT_FOUND
            )

        if not self._has_access(request.user, program):
            return Response(
                {"detail": "Недостаточно прав."}, status=status.HTTP_403_FORBIDDEN
            )

        if case_analytics_requested(request.query_params):
            if "evaluation" in request.query_params and not is_evaluation_manager(request.user, program):
                raise PermissionDenied("У вас нет доступа к выгрузке проектов этой программы.")
            field = get_program_case_field(program)
            query = ProjectCaseQuerySerializer(
                data=request.query_params,
                context={
                    "case_options": field.get_options_list() if field else [],
                    "submission_applicable": program.is_competitive,
                },
            )
            query.is_valid(raise_exception=True)
            return case_projects_download(
                program=program, field=field, selection=query.validated_data
            )

        only_submitted = request.query_params.get("only_submitted") in (
            "1",
            "true",
            "True",
        )
        export_file = build_program_projects_export_file(
            program=program,
            only_submitted=only_submitted,
        )
        return build_xlsx_download_response(
            export_file.binary_data,
            base_name=export_file.base_name,
        )
