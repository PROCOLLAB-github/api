from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.response import Response

from partner_programs.models import PartnerProgram
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services.program_guides import guide_state, mark_guide_seen
from project_rates.workspace_views import PrivateView


class GuideWrite(StrictInput):
    guide = serializers.CharField(max_length=64, trim_whitespace=False)


class ManagementHelpStateView(PrivateView):
    def get(self, request, pk):
        program = get_object_or_404(PartnerProgram, pk=pk)
        return Response(guide_state(program, request.user))

    def post(self, request, pk):
        program = get_object_or_404(PartnerProgram, pk=pk)
        form = GuideWrite(data=request.data)
        form.is_valid(raise_exception=True)
        mark_guide_seen(program, request.user, form.validated_data["guide"])
        return Response(guide_state(program, request.user))
