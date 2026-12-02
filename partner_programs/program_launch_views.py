from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from partner_programs.models import PartnerProgram
from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services import program_launch as service
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP


class CreateInput(StrictInput):
    name = serializers.CharField(max_length=255)
    format = serializers.ChoiceField(choices=PartnerProgram.PROGRAM_FORMATS)
    idempotency_key = serializers.UUIDField()


class ListInput(StrictInput):
    search = serializers.CharField(max_length=255, allow_blank=True, default="")
    limit = serializers.IntegerField(min_value=1, max_value=100, default=10)
    offset = serializers.IntegerField(min_value=0, default=0)


class RevisionInput(StrictInput):
    revision = serializers.RegexField(r"\A[a-f0-9]{64}\Z", trim_whitespace=False)


class ReturnInput(StrictInput):
    expected_updated_at = serializers.DateTimeField()


class ProgramCapabilitiesView(ProgramEvaluationView):
    def get(self, request):
        return Response({"can_create_program": service.can_create(request.user)})


class ProgramDraftCreateView(ProgramEvaluationView):
    def post(self, request):
        form = CreateInput(data=request.data)
        form.is_valid(raise_exception=True)
        program, created = service.create_program(request.user, form.validated_data)
        return Response(service.summary(program), status=201 if created else 200)


class ManagedLaunchProgramsView(ProgramEvaluationView):
    def get(self, request):
        form = ListInput(data=request.query_params)
        form.is_valid(raise_exception=True)
        user = request.user
        data = form.validated_data
        rows = PartnerProgram.objects.filter(name__icontains=data["search"])
        if not user.is_active:
            rows = rows.none()
        elif not (
            user.is_superuser
            or (
                user.is_staff
                and user.has_perm("partner_programs.change_partnerprogram")
                and not user.groups.filter(name=SCOPED_ADMIN_GROUP).exists()
            )
        ):
            rows = rows.filter(managers=user)
        rows = rows.order_by("-datetime_created", "-pk")
        limit, offset = data["limit"], data["offset"]
        end = offset + limit
        count = rows.count()

        def link(to):
            query = request.query_params.copy()
            query["offset"] = to
            return request.build_absolute_uri(f"{request.path}?{query.urlencode()}")

        return Response(
            {
                "count": count,
                "next": link(end) if end < count else None,
                "previous": link(max(0, offset - limit)) if offset else None,
                "results": [service.summary(row) for row in rows[offset:end]],
            }
        )


class ManagementOverviewView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(
            service.management_data(service.managed_program(pk, request.user))
        )


class ManagementSettingsView(ProgramEvaluationView):
    def patch(self, request, pk, section):
        if section not in ("basic", "dates"):
            raise NotFound()
        program = service.save_settings(pk, request.user, section, request.data)
        return Response(service.management_data(program))


class ManagementCasesView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(service.case_settings(pk, request.user))

    def patch(self, request, pk):
        return Response(service.save_cases(pk, request.user, request.data))


class ProgramReadinessView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(service.readiness(pk, request.user))


class ProgramPreviewView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(service.preview_program(pk, request.user, request))


class ProgramPublishView(ProgramEvaluationView):
    def post(self, request, pk):
        form = RevisionInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(
            service.publish_program(pk, request.user, form.validated_data["revision"])
        )


class ProgramReturnToDraftView(ProgramEvaluationView):
    def post(self, request, pk):
        form = ReturnInput(data=request.data)
        form.is_valid(raise_exception=True)
        program = service.return_to_draft(
            pk, request.user, form.validated_data["expected_updated_at"]
        )
        return Response(service.management_data(program))
