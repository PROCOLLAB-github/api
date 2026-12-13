"""Read-only API Angular-виджета, отдельно от manager-only и React endpoints."""

from django.shortcuts import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from partner_programs.launch_visibility import apply_launch_cache_control, enforce_launch_visibility
from partner_programs.models import PartnerProgram
from partner_programs.permissions import active_programs
from partner_programs.serializers.role_analytics import (
    ProgramRoleWidgetSerializer,
    SolutionProgramRoleWidgetSerializer,
)
from partner_programs.services.role_analytics import build_program_role_widget


class ProgramRoleWidgetAPIView(APIView):
    """Отдельный безопасный GET-контракт без доступа к менеджерской аналитике."""

    permission_classes = [IsAuthenticated]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        return apply_launch_cache_control(request._request, response)

    def get(self, request, pk):
        """Определяет роль по серверным связям и сериализует только её метрики."""
        program = get_object_or_404(active_programs(PartnerProgram.objects.all()), pk=pk)
        enforce_launch_visibility(request, program)
        data = build_program_role_widget(
            program, request.user, participant_view=request.query_params.get("role") == "participant"
        )
        serializer = (
            SolutionProgramRoleWidgetSerializer if program.solution_storage_mode == "solution"
            else ProgramRoleWidgetSerializer
        )
        response = Response(serializer(data).data)
        response["Cache-Control"] = "private, no-store"
        return response
