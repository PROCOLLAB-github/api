from django.core.exceptions import ValidationError
from rest_framework import serializers
from rest_framework.exceptions import ValidationError as ApiValidationError
from rest_framework.response import Response

from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services import program_materials as materials


class MaterialInput(StrictInput):
    title = serializers.CharField(max_length=255)
    url = serializers.CharField(
        max_length=200, required=False, allow_null=True, allow_blank=True
    )
    file = serializers.CharField(
        max_length=200, required=False, allow_null=True, allow_blank=True
    )


class MaterialVersion(StrictInput):
    expected_updated_at = serializers.DateTimeField()


class MaterialUpdateInput(MaterialInput):
    expected_updated_at = serializers.DateTimeField()


def material_error(error):
    if getattr(error, "code", None) == "stale_material":
        return Response({"code": error.code, "detail": error.message}, status=409)
    raise ApiValidationError({"detail": " ".join(error.messages)}) from error


class ProgramMaterialsView(ProgramEvaluationView):
    def get(self, request, pk):
        program = materials.managed_program(pk, request.user)
        return Response(
            [materials.material_data(row) for row in materials.material_rows(program.pk)]
        )

    def post(self, request, pk):
        form = MaterialInput(data=request.data)
        form.is_valid(raise_exception=True)
        try:
            row = materials.save_material(pk, request.user, form.validated_data)
        except ValidationError as error:
            return material_error(error)
        return Response(materials.material_data(row), status=201)


class ProgramMaterialView(ProgramEvaluationView):
    def patch(self, request, pk, material_id):
        form = MaterialUpdateInput(data=request.data)
        form.is_valid(raise_exception=True)
        try:
            row = materials.save_material(
                pk, request.user, form.validated_data, material_id
            )
        except ValidationError as error:
            return material_error(error)
        return Response(materials.material_data(row))

    def delete(self, request, pk, material_id):
        form = MaterialVersion(data=request.query_params)
        form.is_valid(raise_exception=True)
        try:
            materials.delete_material(
                pk, request.user, material_id, form.validated_data["expected_updated_at"]
            )
        except ValidationError as error:
            return material_error(error)
        return Response(status=204)
