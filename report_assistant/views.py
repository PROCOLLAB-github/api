from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from . import service
from .errors import ReportError


class ReportEndpoint(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def handle_exception(self, exc):
        if isinstance(exc, ReportError):
            return Response({"detail": exc.detail}, status=exc.status)
        return super().handle_exception(exc)

    def finalize_response(self, *args, **kwargs):
        response = super().finalize_response(*args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response


class ReportPrograms(ReportEndpoint):
    def get(self, request):
        return Response(service.program_list(request.user))


class ReportQuery(ReportEndpoint):
    read_only_report = True

    def post(self, request, pk):
        return Response(service.ask(request.user, pk, request.data, "web"))


class ReportExcel(ReportEndpoint):
    def get(self, request, pk, result_id):
        return service.download(request.user, pk, result_id, "web")
