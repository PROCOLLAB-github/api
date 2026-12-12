from django.shortcuts import get_object_or_404
from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.services.evaluation_access import managed_program
from partner_programs.services.project_team_snapshot import project_team_snapshot


class ProgramProjectTeamView(ProgramEvaluationView):
    def get(self, request, pk, link_id):
        program = managed_program(pk, request.user)
        link = get_object_or_404(
            program.program_projects.select_related("project__leader"), pk=link_id
        )
        return Response(project_team_snapshot(link))
