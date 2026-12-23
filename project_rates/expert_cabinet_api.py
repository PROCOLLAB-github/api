import json

from rest_framework import serializers
from rest_framework.exceptions import APIException
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from partner_programs.serializers import ProgramProjectFilterRequestSerializer
from project_rates.expert_cabinet import cabinet_applications


class ApplicationsQuery(serializers.Serializer):
    status = serializers.ChoiceField(choices=["pending", "completed"], default="pending")
    q = serializers.CharField(  # noqa: VNE001
        max_length=200, allow_blank=True, default=""
    )
    program_id = serializers.IntegerField(
        min_value=1, max_value=2**53 - 1, required=False
    )
    filters = serializers.CharField(max_length=4000, required=False)
    limit = serializers.IntegerField(min_value=1, max_value=100, default=20)
    offset = serializers.IntegerField(min_value=0, default=0)

    def to_internal_value(self, data):
        unknown = sorted(set(data) - set(self.fields))
        if unknown:
            raise serializers.ValidationError(
                {key: "Неизвестное поле." for key in unknown}
            )
        return super().to_internal_value(data)

    def validate_filters(self, value):
        try:
            filters = json.loads(value)
        except ValueError as exc:
            raise serializers.ValidationError("Не удалось прочитать фильтры.") from exc
        validator = ProgramProjectFilterRequestSerializer(data={"filters": filters})
        validator.is_valid(raise_exception=True)
        return validator.validated_data["filters"]

    def validate(self, attrs):
        if attrs.get("filters") and not attrs.get("program_id"):
            raise serializers.ValidationError("Выберите программу для фильтрации.")
        return attrs


class CabinetApplicationsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = ApplicationsQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(cabinet_applications(request.user, query.validated_data))

    def handle_exception(self, exc):
        response = super().handle_exception(exc)
        if not isinstance(exc, APIException):
            return response
        errors = []
        code = exc.default_code
        detail = str(exc.detail)
        if isinstance(exc, serializers.ValidationError):
            code = "validation_error"
            detail = "Проверьте данные запроса."
            if isinstance(exc.detail, dict):
                errors = [
                    {
                        "path": key,
                        "code": "invalid",
                        "detail": str(value[0] if isinstance(value, list) else value),
                        "field_id": None,
                    }
                    for key, value in exc.detail.items()
                ]
        if response.status_code == 401:
            code = "authentication_required"
        response.data = dict(code=code, detail=detail, errors=errors, meta={})
        return response

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "no-referrer"
        return response
