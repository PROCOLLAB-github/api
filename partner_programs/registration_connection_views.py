from rest_framework import serializers
from rest_framework.response import Response

from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services.external_registration import request_connection
from partner_programs.services.native_registration import settings_data
from project_rates.workspace_views import PrivateView


class ConnectionWrite(StrictInput):
    url = serializers.CharField(max_length=200)
    comment = serializers.CharField(max_length=2000, allow_blank=True, default="")
    contact = serializers.CharField(max_length=500, allow_blank=True, default="")


class RegistrationConnectionView(PrivateView):
    def post(self, request, pk):
        form = ConnectionWrite(data=request.data)
        form.is_valid(raise_exception=True)
        program = request_connection(pk, request.user, **form.validated_data)
        return Response(settings_data(program))
