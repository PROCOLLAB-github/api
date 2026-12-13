from rest_framework import serializers
from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.serializers.project_case_drilldown import ProjectCaseQuerySerializer
from partner_programs.services import project_bulk_actions as service
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import managed_program


class ProjectBulkIdsInput(StrictInput):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        max_length=service.MAX_PROJECTS,
        error_messages={"empty": "Выберите хотя бы один проект."},
    )

    def validate_ids(self, values):
        return sorted(set(values))


class ProjectBulkPreviewInput(ProjectBulkIdsInput):
    action = serializers.ChoiceField(choices=("submit", "assign"))
    expert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False, max_length=1000
    )

    def validate(self, attrs):
        if attrs["action"] == "assign" and not attrs.get("expert_ids"):
            raise serializers.ValidationError(
                {"detail": "Выберите хотя бы одного эксперта."}
            )
        if attrs["action"] == "submit" and "expert_ids" in attrs:
            raise serializers.ValidationError(
                {"detail": "Для сдачи проекта не требуется выбирать экспертов."}
            )
        if "expert_ids" in attrs:
            attrs["expert_ids"] = sorted(set(attrs["expert_ids"]))
        return attrs


class ProjectBulkApplyInput(ProjectBulkPreviewInput):
    preview_token = serializers.CharField(max_length=4000)


def validated(serializer, data):
    payload = serializer(data=data)
    payload.is_valid(raise_exception=True)
    return payload.validated_data


class ProjectBulkSelectionView(ProgramEvaluationView):
    def get(self, request, pk):
        program = managed_program(pk, request.user)
        field = get_program_case_field(program)
        query = ProjectCaseQuerySerializer(
            data=request.query_params,
            context={
                "case_options": field.get_options_list() if field else [],
                "submission_applicable": program.is_competitive,
            },
        )
        query.is_valid(raise_exception=True)
        return Response(service.selection(program, query.validated_data))


class ProjectBulkExpertsView(ProgramEvaluationView):
    def post(self, request, pk):
        data = validated(ProjectBulkIdsInput, request.data)
        return Response(service.assignment_experts(pk, request.user, data["ids"]))


class ProjectBulkPreviewView(ProgramEvaluationView):
    def post(self, request, pk):
        data = validated(ProjectBulkPreviewInput, request.data)
        return Response(service.preview(pk, request.user, data))


class ProjectBulkApplyView(ProgramEvaluationView):
    def post(self, request, pk):
        data = validated(ProjectBulkApplyInput, request.data)
        return Response(service.apply(pk, request.user, data))
