from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.services import management_project_fields as service
from partner_programs.services.program_launch import managed_program


class ManagementProjectFieldsView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(service.project_fields_data(managed_program(pk, request.user)))

    def post(self, request, pk):
        program = service.save_project_field(pk, request.user, request.data)
        return Response(service.project_fields_data(program), status=201)


class ManagementProjectFieldView(ProgramEvaluationView):
    def patch(self, request, pk, field_id):
        program = service.save_project_field(pk, request.user, request.data, field_id)
        return Response(service.project_fields_data(program))

    def delete(self, request, pk, field_id):
        program = service.delete_project_field(pk, request.user, field_id)
        return Response(service.project_fields_data(program))
