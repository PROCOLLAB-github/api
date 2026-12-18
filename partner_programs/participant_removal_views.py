from rest_framework import serializers
from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services import participant_removal as service


class RegistrationSelectionInput(StrictInput):
    registration_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=service.MAX_REGISTRATION_ID),
        allow_empty=False,
        max_length=service.MAX_REGISTRATIONS,
    )


class RegistrationConfirmationInput(RegistrationSelectionInput):
    preview_token = serializers.CharField(max_length=service.MAX_PREVIEW_TOKEN_LENGTH)


class ProgramParticipantRemovalPreviewView(ProgramEvaluationView):
    def post(self, request, program_id):
        form = RegistrationSelectionInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(
            service.preview_removal(
                program_id, request.user, form.validated_data["registration_ids"]
            )
        )


class ProgramParticipantRemovalApplyView(ProgramEvaluationView):
    def post(self, request, program_id):
        form = RegistrationConfirmationInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(
            service.apply_removal(
                program_id,
                request.user,
                form.validated_data["registration_ids"],
                form.validated_data["preview_token"],
            )
        )
