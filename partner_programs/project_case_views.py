from rest_framework import serializers
from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services import project_case_change as service


class CaseInput(StrictInput):
    case_name = serializers.CharField(max_length=1000, trim_whitespace=False)


class CaseConfirmationInput(CaseInput):
    preview_token = serializers.CharField(max_length=4000)


class ProgramProjectCaseView(ProgramEvaluationView):
    def get(self, request, pk, link_id):
        return Response(service.case_settings(pk, link_id, request.user))


class ProgramProjectCasePreviewView(ProgramEvaluationView):
    def post(self, request, pk, link_id):
        form = CaseInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(
            service.preview_case_change(pk, link_id, request.user, form.validated_data["case_name"])
        )


class ProgramProjectCaseApplyView(ProgramEvaluationView):
    def post(self, request, pk, link_id):
        form = CaseConfirmationInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        return Response(
            service.apply_case_change(
                pk, link_id, request.user, data["case_name"], data["preview_token"]
            )
        )
