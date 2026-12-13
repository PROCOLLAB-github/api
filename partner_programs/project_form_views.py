from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.services.program_launch import managed_program
from partner_programs.services.project_form import project_form_data, save_project_form


class ManagementProjectFormView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(project_form_data(managed_program(pk, request.user)))

    def put(self, request, pk):
        return Response(save_project_form(pk, request.user, request.data))
