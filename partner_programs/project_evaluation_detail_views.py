from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.services.evaluation_access import managed_program
from partner_programs.services.project_evaluation_detail import project_evaluation_detail


class ProgramProjectEvaluationDetailView(ProgramEvaluationView):
    def get(self, request, pk, link_id):
        program = managed_program(pk, request.user)
        return Response(project_evaluation_detail(program, link_id))
