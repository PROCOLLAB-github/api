"""Organizer and Django admin operations on legacy Project field definitions."""

from uuid import uuid4

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from partner_programs.constants import PROGRAM_CASE_FIELD_NAME
from partner_programs.models import PartnerProgramField
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services.program_launch import managed_program, require_legacy_project_form
from partner_programs.services.project_fields import preserve_legacy_submitted_forms
from partner_programs.services.project_field_definitions import (
    CHOICE_TYPES,
    OPTIONS_TYPES,
    validate_project_field_deletion,
)


EDITABLE_TYPES = {"text", "textarea", "checkbox", "select", "file", "url"}
REQUIRED_BY_DEFAULT = True
UNAVAILABLE_TYPE = "Этот тип пока недоступен для заполнения в кабинете участника."


class ProjectFieldInput(StrictInput):
    label = serializers.CharField(max_length=256)
    field_type = serializers.ChoiceField(choices=PartnerProgramField.FIELD_TYPES)
    is_required = serializers.BooleanField(required=False, default=REQUIRED_BY_DEFAULT)
    help_text = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=4000
    )
    options = serializers.ListField(
        child=serializers.CharField(max_length=1000), max_length=200
    )


def project_fields(program):
    return program.fields.exclude(name=PROGRAM_CASE_FIELD_NAME)


def field_data(field):
    return {
        "id": field.pk,
        "name": field.name,
        "label": field.label,
        "field_type": field.field_type,
        "is_required": field.is_required,
        "is_visible": field.is_visible,
        "help_text": field.help_text or "",
        "options": field.get_options_list(),
        "answers_count": field.answers_count,
    }


def project_fields_data(program):
    return {
        "fields": [
            field_data(field)
            for field in project_fields(program).annotate(answers_count=Count("values")).order_by("pk")
        ]
    }


def get_project_field(program, field_id):
    return get_object_or_404(project_fields(program), pk=field_id)


def _options(field_type, options):
    if field_type not in OPTIONS_TYPES:
        return ""
    if not options and field_type in CHOICE_TYPES:
        raise serializers.ValidationError({"options": "Укажите хотя бы один вариант ответа."})
    if any("|" in option for option in options):
        raise serializers.ValidationError({"options": "Варианты не должны содержать символ |."})
    if len({option.casefold() for option in options}) != len(options):
        raise serializers.ValidationError({"options": "Варианты ответа не должны повторяться."})
    return "|".join(options)


@transaction.atomic
def save_project_field(program_id, user, payload, field_id=None, *, is_visible=None):
    program = managed_program(program_id, user, lock=True)
    require_legacy_project_form(program)
    inputs = ProjectFieldInput(data=payload, partial=field_id is not None)
    inputs.is_valid(raise_exception=True)
    data = inputs.validated_data
    preserve_legacy_submitted_forms(program)
    field = (
        get_object_or_404(project_fields(program).select_for_update(), pk=field_id)
        if field_id is not None
        else PartnerProgramField(partner_program=program, name=f"custom_{uuid4().hex}")
    )
    field_type = data.get("field_type", field.field_type)
    type_changed = field_type != field.field_type
    if field_type not in EDITABLE_TYPES:
        errors = {}
        if field_id is None or type_changed:
            errors["field_type"] = UNAVAILABLE_TYPE
        elif data.get("is_required") and not field.is_required:
            errors["is_required"] = "Этот тип поля пока нельзя сделать обязательным."
        elif "options" in data and data["options"] != field.get_options_list():
            errors["options"] = "Варианты ответа для этого типа поля сейчас недоступны."
        if errors:
            raise serializers.ValidationError(errors)
    if field_id is None or type_changed or (
        "options" in data and data["options"] != field.get_options_list()
    ):
        field.options = _options(field_type, data.get("options", []))
    if is_visible is not None:
        field.is_visible = is_visible
    for key in ("label", "field_type", "is_required", "help_text"):
        if key in data:
            setattr(field, key, data[key])
    try:
        field.full_clean()
        field.save()
    except ModelValidationError as error:
        raise serializers.ValidationError(error.message_dict) from error
    return program


@transaction.atomic
def delete_project_field(program_id, user, field_id):
    program = managed_program(program_id, user, lock=True)
    require_legacy_project_form(program)
    preserve_legacy_submitted_forms(program)
    field = get_object_or_404(project_fields(program).select_for_update(), pk=field_id)
    try:
        validate_project_field_deletion(field)
    except ModelValidationError as error:
        raise serializers.ValidationError({"detail": error.messages[0]}) from error
    field.delete()
    return program
