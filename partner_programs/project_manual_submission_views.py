from rest_framework import serializers
from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services import project_manual_submission as service


class SubmissionConfirmationInput(StrictInput):
    preview_token = serializers.CharField(max_length=4000)


class ProgramProjectSubmissionPreviewView(ProgramEvaluationView):
    def get(self, request, pk, link_id):
        return Response(service.preview_manual_submission(pk, link_id, request.user))


class ProgramProjectSubmissionApplyView(ProgramEvaluationView):
    def post(self, request, pk, link_id):
        form = SubmissionConfirmationInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(
            service.apply_manual_submission(
                pk, link_id, request.user, form.validated_data["preview_token"]
            )
        )
