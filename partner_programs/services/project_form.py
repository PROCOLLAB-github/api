"""Read and update the legacy project form in one organizer transaction."""

import hashlib
import json

from django.db import transaction
from django.db.models import Count
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from partner_programs.project_form_policy import (
    PROJECT_SECTIONS,
    STANDARD_FIELDS,
    project_sections,
)
from partner_programs.serializers.program_launch import StrictInput
from partner_programs.services import management_project_fields as fields_service
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.program_launch import (
    managed_program,
    require_legacy_project_form,
    save_cases,
    save_settings,
)
from partner_programs.services.project_fields import preserve_legacy_submitted_forms
from project_rates.workspace import WorkspaceConflict


FORM_TYPES = ("text", "textarea", "select", "file", "url")


class ProjectFormFieldInput(fields_service.ProjectFieldInput):
    id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    is_visible = serializers.BooleanField(required=False)
    is_required = serializers.BooleanField(required=False)
    help_text = serializers.CharField(required=False, allow_blank=True, max_length=4000)


class ProjectFormInput(StrictInput):
    expected_updated_at = serializers.DateTimeField()
    expected_revision = serializers.CharField(max_length=64)
    cases = serializers.ListField(child=serializers.CharField(max_length=1000))
    team_min_size = serializers.IntegerField(required=False, allow_null=True)
    team_max_size = serializers.IntegerField(required=False, allow_null=True)
    fields = ProjectFormFieldInput(many=True)
    sections = serializers.DictField(child=serializers.BooleanField(), required=False)

    def validate_sections(self, value):
        if value.keys() - set(PROJECT_SECTIONS):
            raise ValidationError("Выберите доступные разделы проекта.")
        return value

    def validate_fields(self, rows):
        ids = [row["id"] for row in rows if row.get("id") is not None]
        if len(set(ids)) != len(ids):
            raise ValidationError("Поле указано несколько раз.")
        return rows


def project_form_data(program):
    require_legacy_project_form(program)
    fields = [
        {
            **fields_service.field_data(field),
            "standard": field.name in STANDARD_FIELDS,
            "editable_type": (
                field.field_type in FORM_TYPES
                and field.name not in STANDARD_FIELDS
            ),
            "show_filter": field.show_filter,
            "can_delete": field.name not in STANDARD_FIELDS and not field.answers_count,
        }
        for field in fields_service.project_fields(program)
        .annotate(answers_count=Count("values"))
        .order_by("pk")
    ]
    case = get_program_case_field(program)
    counts = (
        dict(
            case.values.values("value_text")
            .annotate(total=Count("program_project", distinct=True))
            .values_list("value_text", "total")
        )
        if case
        else {}
    )
    case_options = case.get_options_list() if case else []
    # Exclude counts so a participant answering meanwhile does not invalidate
    # a configuration edit. The write validators check current answer rows.
    revision_data = [
        project_sections(program),
        [case.pk, case.name, case.label, case.field_type, case.options] if case else None,
        [
            {key: value for key, value in row.items() if key not in ("answers_count", "can_delete")}
            for row in fields
        ],
    ]
    revision = hashlib.sha256(
        json.dumps(revision_data, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return {
        "updated_at": program.datetime_updated,
        "revision": revision,
        "has_projects": program.program_projects.exists(),
        "sections": project_sections(program),
        "cases": [
            {"name": option, "projects_count": counts.get(option, 0)}
            for option in case_options
        ],
        "case_required": bool(case)
        or program.program_format in ("case_championship", "hackathon"),
        "case_label": (
            case.label
            if case
            else ("Задача или трек" if program.program_format == "hackathon" else "Кейс")
        ),
        "team_min_size": program.legacy_team_min_size,
        "team_max_size": program.legacy_team_max_size,
        "fields": fields,
        "supported_types": FORM_TYPES,
    }


@transaction.atomic
def save_project_form(program_id, user, payload):
    program = managed_program(program_id, user, lock=True)
    require_legacy_project_form(program)
    serializer = ProjectFormInput(data=payload)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    # Legacy answer admin writes lock a link before its definitions.
    preserve_legacy_submitted_forms(program)
    list(program.fields.select_for_update().order_by("pk"))
    snapshot = project_form_data(program)
    if (
        data["expected_updated_at"] != program.datetime_updated
        or data["expected_revision"] != snapshot["revision"]
    ):
        raise WorkspaceConflict(
            "stale_project_form",
            "Настройки заявки изменились. Обновите страницу и повторите сохранение.",
        )

    existing = {row["id"]: row for row in snapshot["fields"]}
    kept = {row["id"] for row in data["fields"] if row.get("id") is not None}
    if kept - existing.keys():
        raise ValidationError({"fields": "Поле не относится к этой программе."})

    teams = {
        f"legacy_{key}": data[key]
        for key in ("team_min_size", "team_max_size")
        if key in data and data[key] != snapshot[key]
    }
    if teams:
        program = save_settings(
            program_id,
            user,
            "basic",
            {"expected_updated_at": program.datetime_updated, **teams},
        )

    sections = data.get("sections", {})
    sections_changed = any(snapshot["sections"][key] != value for key, value in sections.items())
    if sections_changed:
        program.project_sections = {**program.project_sections, **sections}
        program.save(update_fields=["project_sections", "datetime_updated"])

    fields_changed = False
    for field_id in existing.keys() - kept:
        if existing[field_id]["standard"]:
            raise ValidationError({"fields": "Стандартное поле можно скрыть в форме проекта."})
        fields_service.delete_project_field(program_id, user, field_id)
        fields_changed = True
    for item in data["fields"]:
        field_id = item.get("id")
        previous = existing.get(field_id)
        changes = {
            key: value
            for key, value in item.items()
            if key != "id" and (previous is None or value != previous[key])
        }
        if not changes:
            continue
        if previous and previous["standard"] and "field_type" in changes:
            raise ValidationError({"fields": "Нельзя изменить тип стандартного поля."})
        if previous and previous["field_type"] not in FORM_TYPES:
            if {"field_type", "is_required", "options"} & changes.keys():
                raise ValidationError({"fields": "Сохраните настройки существующего специального поля."})
        elif "field_type" in changes and changes["field_type"] not in FORM_TYPES:
            raise ValidationError({"fields": "Этот тип недоступен для новых полей."})
        visibility = changes.pop("is_visible", None)
        fields_service.save_project_field(program_id, user, changes, field_id, is_visible=visibility)
        fields_changed = True

    if data["cases"] != [case["name"] for case in snapshot["cases"]]:
        save_cases(
            program_id,
            user,
            {"expected_updated_at": program.datetime_updated, "options": data["cases"]},
        )
        program.refresh_from_db(fields=["datetime_updated"])
    elif fields_changed and not (teams or sections_changed):
        program.save(update_fields=["datetime_updated"])
    return project_form_data(program)
