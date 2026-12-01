from django.utils.cache import add_never_cache_headers
from django.utils.translation import override
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from partner_programs.services.evaluation_access import managed_program
from partner_programs.services.management_criteria import criteria_data, save_criteria
from partner_programs.services.results import ResultsQuery, results_data
from partner_programs.services.results_excel import results_workbook_response


class ProgramEvaluationView(APIView):
    permission_classes = [IsAuthenticated]

    def dispatch(self, *args, **kwargs):
        with override("ru"):
            return super().dispatch(*args, **kwargs)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response


class ManagementCriteriaView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(criteria_data(managed_program(pk, request.user)))

    def put(self, request, pk):
        return Response(save_criteria(pk, request.user, request.data))


class ManagementResultsView(ProgramEvaluationView):
    def get(self, request, pk):
        program = managed_program(pk, request.user)
        query = ResultsQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        values = {**query.validated_data, "scope": "current"}
        return Response(results_data(program, values))


class ManagementResultsExportView(ProgramEvaluationView):
    def get(self, request, pk):
        program = managed_program(pk, request.user)
        query = ResultsQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        return results_workbook_response(results_data(program, query.validated_data))
