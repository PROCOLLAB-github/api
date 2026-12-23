from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone, translation
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from partner_programs.models import PartnerProgram
from partner_programs.permissions import active_programs
from partner_programs.services.evaluation_access import managed_program
from project_rates import workspace as service
from project_rates import workspace_allocation
from project_rates.models import ExpertInvitation
from project_rates.roster_excel import roster_excel_response
from users.models import CustomUser


class InvitationThrottle(SimpleRateThrottle):
    scope = "expert_invitation"
    rate = "30/min"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class ExpertInvitationWrite(serializers.Serializer):
    email = serializers.EmailField(
        max_length=254,
        error_messages={"invalid": "Введите корректный адрес электронной почты."},
    )
    all_cases = serializers.BooleanField(default=True)
    case_names = serializers.ListField(
        child=serializers.CharField(allow_null=True, max_length=1000),
        max_length=1000,
        required=False,
        default=list,
    )


class RevisionWrite(serializers.Serializer):
    revision = serializers.CharField(max_length=64)


class CaseScopeWrite(RevisionWrite):
    all_cases = serializers.BooleanField()
    case_names = serializers.ListField(
        child=serializers.CharField(
            allow_null=True, max_length=1000, trim_whitespace=False
        ),
        max_length=1000,
    )


class ExpertRosterQuery(serializers.Serializer):
    q = serializers.CharField(max_length=200, allow_blank=True, default="")
    status = serializers.ChoiceField(
        choices=("all", "joined", "pending", "expired", "revoked"), default="all"
    )


class ExpertsBulkWrite(CaseScopeWrite):
    action = serializers.ChoiceField(choices=("cases", "resend", "revoke"))
    expert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), max_length=10000, default=list
    )
    invitation_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), max_length=10000, default=list
    )
    all_cases = serializers.BooleanField(default=True)
    case_names = serializers.ListField(
        child=serializers.CharField(
            allow_null=True, max_length=1000, trim_whitespace=False
        ),
        max_length=1000,
        default=list,
    )


class ProjectExpertsWrite(RevisionWrite):
    project_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=10000
    )
    expert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), max_length=1000
    )
    mode = serializers.ChoiceField(choices=["add", "replace"], default="add")


class CasePoolWrite(serializers.Serializer):
    case_name = serializers.CharField(allow_null=True, max_length=1000)
    expert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), max_length=1000
    )


class AllocationOverrideWrite(serializers.Serializer):
    project_id = serializers.IntegerField(min_value=1)
    expert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), max_length=1000
    )


class AllocationWrite(serializers.Serializer):
    expert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), max_length=1000
    )
    project_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False, max_length=10000
    )
    case_pools = CasePoolWrite(many=True, required=False, max_length=1000)
    revision = serializers.CharField(max_length=64, required=False)
    seed = serializers.IntegerField(min_value=0, max_value=2147483647, required=False)
    previous_plan_token = serializers.CharField(max_length=500000, required=False)
    assignment_overrides = AllocationOverrideWrite(
        many=True, required=False, max_length=10000
    )


class AllocationApplyWrite(serializers.Serializer):
    plan_token = serializers.CharField(max_length=500000)


class QuotaPreviewWrite(serializers.Serializer):
    required_evaluators = serializers.IntegerField(min_value=1, max_value=1000)


class QuotaWrite(QuotaPreviewWrite, RevisionWrite):
    pass


@translation.override("ru")
def validated(serializer_type, data):
    serializer = serializer_type(data=data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class PrivateView(APIView):
    permission_classes = [IsAuthenticated]

    def dispatch(self, request, *args, **kwargs):
        with translation.override("ru"):
            return super().dispatch(request, *args, **kwargs)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        response["Referrer-Policy"] = "no-referrer"
        return response


class ExpertsView(PrivateView):
    def get(self, request, pk):
        return Response(service.workspace_data(managed_program(pk, request.user)))

    def post(self, request, pk):
        data = validated(ExpertInvitationWrite, request.data)
        scope = {"all_cases": data["all_cases"], "case_names": data["case_names"]}
        return Response(
            service.invite(pk, request.user, data["email"], scope=scope), status=201
        )


class ExpertsExportView(PrivateView):
    def get(self, request, pk):
        program = managed_program(pk, request.user)
        return roster_excel_response(
            program, validated(ExpertRosterQuery, request.query_params)
        )


class ExpertsBulkView(PrivateView):
    def post(self, request, pk):
        return Response(
            service.bulk_experts(
                pk, request.user, validated(ExpertsBulkWrite, request.data)
            )
        )


class ExpertCaseScopeView(PrivateView):
    def put(self, request, pk, expert_id):
        return Response(
            service.save_case_scope(
                pk, request.user, expert_id, validated(CaseScopeWrite, request.data)
            )
        )


class InvitationActionView(PrivateView):
    def post(self, request, pk, invitation_id, action):
        if action == "cases":
            return Response(
                service.save_invitation_case_scope(
                    pk,
                    request.user,
                    invitation_id,
                    validated(CaseScopeWrite, request.data),
                )
            )
        if action == "revoke":
            service.revoke(pk, request.user, invitation_id)
            return Response(status=204)
        if action == "resend":
            return Response(service.resend(pk, request.user, invitation_id))
        return Response(status=404)


class ProjectExpertsView(PrivateView):
    def post(self, request, pk):
        return Response(
            service.save_project_experts(
                pk, request.user, validated(ProjectExpertsWrite, request.data)
            )
        )


class AllocationView(PrivateView):
    def post(self, request, pk):
        return Response(
            workspace_allocation.preview_allocation(
                pk, request.user, validated(AllocationWrite, request.data)
            )
        )


class AllocationApplyView(PrivateView):
    def post(self, request, pk):
        data = validated(AllocationApplyWrite, request.data)
        return Response(
            workspace_allocation.apply_allocation(pk, request.user, data["plan_token"])
        )


class EvaluatorsView(PrivateView):
    def post(self, request, pk):
        data = validated(QuotaPreviewWrite, request.data)
        return Response(
            workspace_allocation.preview_quota(
                pk, request.user, data["required_evaluators"]
            )
        )

    def put(self, request, pk):
        return Response(
            workspace_allocation.save_quota(
                pk, request.user, validated(QuotaWrite, request.data)
            )
        )


class CabinetQuery(serializers.Serializer):
    status = serializers.ChoiceField(choices=("pending", "completed"), default="pending")
    q = serializers.CharField(  # noqa: VNE001
        max_length=200, required=False, allow_blank=True
    )
    program_id = serializers.IntegerField(min_value=1, required=False)
    limit = serializers.IntegerField(min_value=1, max_value=100, default=20)
    offset = serializers.IntegerField(min_value=0, default=0)


class MyProgramsView(PrivateView):
    def get(self, request):
        data = service.my_programs(request.user)
        if request.query_params.get("include") == "projects":
            from project_rates.expert_cabinet import cabinet_projects

            query = validated(CabinetQuery, request.query_params)
            joined = [row["id"] for row in data["results"] if row["status"] == "joined"]
            data["projects"] = cabinet_projects(request.user, query, joined)
        return Response(data)


class AcceptOwnInvitationView(PrivateView):
    @transaction.atomic
    def post(self, request, invitation_id):
        invitation = get_object_or_404(
            ExpertInvitation.objects,
            pk=invitation_id,
            email__iexact=request.user.email,
        )
        get_object_or_404(
            active_programs(PartnerProgram.objects.select_for_update()),
            pk=invitation.partner_program_id,
        )
        invitation = get_object_or_404(
            ExpertInvitation.objects.select_for_update(),
            pk=invitation.pk,
        )
        service.accept_invitation(invitation, request.user)
        return Response({"program_id": invitation.partner_program_id, "accepted": True})


class InvitedRegistration(serializers.ModelSerializer):
    password = serializers.CharField(min_length=8, max_length=128, write_only=True)
    repeat_password = serializers.CharField(write_only=True)
    accept_policy = serializers.BooleanField()
    accept_age = serializers.BooleanField()

    class Meta:
        model = CustomUser
        fields = [
            "first_name",
            "last_name",
            "password",
            "repeat_password",
            "accept_policy",
            "accept_age",
        ]

    def validate(self, attrs):
        if not attrs["accept_policy"] or not attrs["accept_age"]:
            raise ValidationError("Подтвердите согласия платформы.")
        if attrs["password"] != attrs["repeat_password"]:
            raise ValidationError({"repeat_password": "Пароли не совпадают."})
        candidate = CustomUser(
            first_name=attrs["first_name"],
            last_name=attrs["last_name"],
            email=self.context["email"],
        )
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as error:
            raise ValidationError({"password": error.messages})
        return attrs


class PublicInvitationView(PrivateView):
    permission_classes = [AllowAny]
    throttle_classes = [InvitationThrottle]

    def get(self, request, token):
        invitation = service.token_invitation(token, allow_accepted=True)
        accounts = list(CustomUser.objects.filter(email__iexact=invitation.email))
        account = service.invited_account(accounts)
        return Response(
            {
                **service.expert_invitation_data(invitation),
                "program": service.program_card(invitation.partner_program),
                "account_exists": bool(accounts),
                "login_email": account.email if account else invitation.email,
                "matches_account": bool(
                    request.user.is_authenticated
                    and request.user.email.lower() == invitation.email.lower()
                ),
            }
        )


class PublicInvitationActionView(PublicInvitationView):
    def get(self, request, token, action):
        return Response(status=405)

    def post(self, request, token, action):
        try:
            with transaction.atomic():
                invitation = service.token_invitation(token, allow_accepted=True)
                get_object_or_404(
                    active_programs(PartnerProgram.objects.select_for_update()),
                    pk=invitation.partner_program_id,
                )
                invitation = service.token_invitation(
                    token, lock=True, allow_accepted=True
                )
                if action == "accept":
                    service.accept_invitation(invitation, request.user)
                    return Response(
                        {"program_id": invitation.partner_program_id, "accepted": True}
                    )
                if action != "register":
                    return Response(status=404)
                if (
                    invitation.status != "pending"
                    or invitation.expires_at <= timezone.now()
                ):
                    raise service.InvitationGone()
                if request.user.is_authenticated:
                    raise PermissionDenied(
                        "Для существующего аккаунта примите приглашение после входа."
                    )
                if CustomUser.objects.filter(email__iexact=invitation.email).exists():
                    raise service.WorkspaceConflict(
                        "account_exists",
                        "Аккаунт с этой почтой уже есть. Войдите, чтобы принять приглашение.",
                    )
                form = InvitedRegistration(
                    data=request.data, context={"email": invitation.email}
                )
                form.is_valid(raise_exception=True)
                values = form.validated_data
                user = CustomUser.objects.create_user(
                    email=invitation.email,
                    first_name=values["first_name"],
                    last_name=values["last_name"],
                    password=values["password"],
                    birthday=None,
                    user_type=CustomUser.EXPERT,
                    is_active=True,
                    onboarding_stage=None,
                )
                service.accept_invitation(invitation, user)
                refresh = RefreshToken.for_user(user)
                return Response(
                    {
                        "access": str(refresh.access_token),
                        "refresh": str(refresh),
                        "program_id": invitation.partner_program_id,
                    },
                    status=201,
                )
        except IntegrityError:
            raise service.WorkspaceConflict(
                "account_exists",
                "Аккаунт уже создан. Войдите, чтобы принять приглашение.",
            )
