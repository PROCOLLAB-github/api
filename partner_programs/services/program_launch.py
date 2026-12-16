"""Organizer settings and publication for production's existing program model."""

import hashlib
import json
from html import unescape
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags
from rest_framework.exceptions import PermissionDenied, ValidationError

from partner_programs.constants import PROGRAM_CASE_FIELD_NAME
from partner_programs.models import PartnerProgram, PartnerProgramField
from partner_programs.program_dates import (
    DATE_FIELDS,
    program_date_errors,
    reopens_program_deadline,
)
from partner_programs.project_team_policy import TEAM_LIMIT_FIELDS, team_limit_errors
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import is_evaluation_manager
from partner_programs.services.native_registration import config_for, native_published, public_link
from project_rates.workspace import WorkspaceConflict

BASIC_FIELDS = (
    "name",
    "city",
    "tag",
    "description",
    "image_address",
    "cover_image_address",
    "mobile_cover_image_address",
    "image_framing",
    "advertisement_image_address",
    "registration_link",
    "presentation_address",
    "landing_url",
    *TEAM_LIMIT_FIELDS,
)
FORMATS = tuple(value for value, _ in PartnerProgram.PROGRAM_FORMATS)
PROJECT_FIELDS = {
    "case_championship": (
        ("solution_description", "Описание решения", "textarea", True),
        ("project_presentation", "Презентация", "file", True),
        ("prototype_url", "Ссылка на прототип", "url", False),
    ),
    "hackathon": (
        ("implementation", "Описание реализации", "textarea", True),
        ("repository", "Репозиторий", "url", True),
        ("launch", "Инструкция запуска", "textarea", True),
        ("demo", "Демо", "url", False),
        ("project_presentation", "Презентация", "file", False),
    ),
}


def can_create(user):
    return bool(
        user.is_authenticated
        and user.is_active
        and user.has_perm("partner_programs.add_partnerprogram")
    )


def managed_program(pk, user, *, lock=False):
    queryset = PartnerProgram.objects.all()
    if lock:
        queryset = queryset.select_for_update()
    program = get_object_or_404(queryset, pk=pk)
    if not is_evaluation_manager(user, program):
        raise PermissionDenied("У вас нет доступа к настройкам этой программы.")
    return program


def summary(program):
    return {
        "id": program.pk,
        "name": program.name,
        "draft": program.draft,
        "program_format": program.program_format,
        "solution_storage_mode": program.solution_storage_mode,
        "updated_at": program.datetime_updated,
        "image_address": program.image_address,
        "image_framing": program.image_framing,
        **{field: getattr(program, field) for field in DATE_FIELDS},
    }


def management_data(program):
    return {
        **summary(program),
        **{field: getattr(program, field) for field in BASIC_FIELDS},
        "is_competitive": program.is_competitive,
        "is_distributed_evaluation": program.is_distributed_evaluation,
    }


@transaction.atomic
def create_program(user, data):
    if not can_create(user):
        raise PermissionDenied("У вас нет права создавать программы.")
    actor = get_user_model().objects.select_for_update().get(pk=user.pk)
    if not can_create(actor):
        raise PermissionDenied("У вас нет права создавать программы.")
    name = data["name"].strip()
    program_format = data["format"]
    if not name or len(name) > 255 or program_format not in FORMATS:
        raise ValidationError("Укажите название и формат программы.")
    key = data["idempotency_key"]
    fingerprint = hashlib.sha256(json.dumps([name, program_format]).encode()).hexdigest()
    previous = PartnerProgram.objects.filter(created_by=actor, creation_key=key).first()
    if previous:
        if previous.creation_fingerprint != fingerprint:
            raise WorkspaceConflict(
                "creation_key_reused", "Этот запрос уже создал другую программу."
            )
        return previous, False
    competitive = program_format in ("case_championship", "hackathon")
    use_solutions = competitive and settings.PROGRAM_SOLUTIONS_ENABLED
    program = PartnerProgram.objects.create(
        name=name,
        tag=name[:40],
        city="",
        draft=True,
        launch_managed=True,
        created_by=actor,
        creation_key=key,
        creation_fingerprint=fingerprint,
        program_format=program_format,
        is_competitive=competitive,
        solution_storage_mode="solution" if use_solutions else "legacy_project",
        solution_template=program_format if use_solutions else None,
        solution_creation_enabled=use_solutions,
    )
    program.managers.add(actor)
    template = PROJECT_FIELDS.get(program_format)
    if template and not use_solutions:
        program.project_sections = dict.fromkeys(("partners", "achievements", "vacancies"), False)
        program.save(update_fields=["project_sections"])
        fields = (("project_description", "Описание проекта", "textarea", False), *template)
        PartnerProgramField.objects.bulk_create(
            PartnerProgramField(
                partner_program=program,
                name=key,
                label=label,
                field_type=kind,
                is_required=required,
            )
            for key, label, kind, required in fields
        )
    return program, True


def validate_dates(program, values, confirm_reopen=False):
    after = {field: values.get(field, getattr(program, field)) for field in DATE_FIELDS}
    errors = program_date_errors(after, require_complete=not program.draft)
    if errors:
        raise ValidationError(errors)
    before = {field: getattr(program, field) for field in DATE_FIELDS}
    if (
        not program.draft
        and not confirm_reopen
        and reopens_program_deadline(before, after, now=timezone.now())
    ):
        raise WorkspaceConflict(
            "reopen_confirmation_required", "Подтвердите повторное открытие завершённого этапа."
        )


def revision_check(program, expected):
    if program.datetime_updated != expected:
        raise WorkspaceConflict(
            "stale_settings",
            "Настройки изменились. Обновите данные и повторите действие.",
        )


@transaction.atomic
def save_settings(pk, user, section, data):
    from partner_programs.serializers.program_launch import SettingsInput

    program = managed_program(pk, user, lock=True)
    form = SettingsInput(data=data, section=section)
    form.is_valid(raise_exception=True)
    values = dict(form.validated_data)
    revision_check(program, values.pop("expected_updated_at"))
    confirm_reopen = values.pop("confirm_reopen", False)
    if section == "dates":
        validate_dates(program, values, confirm_reopen)
    elif any(field in values for field in TEAM_LIMIT_FIELDS):
        errors = team_limit_errors(
            *(values.get(field, getattr(program, field)) for field in TEAM_LIMIT_FIELDS)
        )
        if errors:
            raise ValidationError(errors)
    for field, value in values.items():
        setattr(program, field, value)
    program.save(update_fields=[*values, "datetime_updated"])
    return program


def require_legacy_project_form(program):
    if program.solution_storage_mode == "solution":
        raise WorkspaceConflict(
            "solution_mode",
            "Настройте кейсы и поля в форме отдельной заявки.",
        )


def _case_options(program):
    require_legacy_project_form(program)
    field = get_program_case_field(program)
    return field.get_options_list() if field else []


def case_settings(pk, user):
    program = managed_program(pk, user)
    return {"options": _case_options(program), "updated_at": program.datetime_updated}


@transaction.atomic
def save_cases(pk, user, data):
    from partner_programs.serializers.program_launch import CasesInput
    from partner_programs.services.project_fields import preserve_legacy_submitted_forms

    program = managed_program(pk, user, lock=True)
    require_legacy_project_form(program)
    form = CasesInput(data=data)
    form.is_valid(raise_exception=True)
    revision_check(program, form.validated_data["expected_updated_at"])
    options = form.validated_data["options"]
    preserve_legacy_submitted_forms(program)
    field = get_program_case_field(program, for_update=True)
    try:
        if options:
            field = field or PartnerProgramField(
                partner_program=program,
                name=PROGRAM_CASE_FIELD_NAME,
                label="Задача или трек" if program.program_format == "hackathon" else "Кейс",
            )
            field.field_type = "select"
            field.is_required = field.show_filter = True
            field.options = "|".join(options)
            field.save()
        elif field:
            if field.values.exists():
                raise ValidationError({"options": "Нельзя удалить используемые кейсы."})
            field.delete()
    except DjangoValidationError as exc:
        raise ValidationError(exc.message_dict) from exc
    program.save(update_fields=["datetime_updated"])
    return {"options": options, "updated_at": program.datetime_updated}


def _registration_problem(program):
    if native_published(program):
        return None
    if not program.registration_link:
        return "Выберите способ регистрации и сохраните анкету."
    try:
        URLValidator(schemes=("http", "https"))(program.registration_link)
        if not urlsplit(program.registration_link).hostname:
            raise ValueError
    except (DjangoValidationError, TypeError, ValueError):
        return "Укажите действующую ссылку http или https на форму регистрации."
    return None


def _date_problem(program):
    if None in (
        program.datetime_started,
        program.datetime_finished,
        program.datetime_registration_ends,
    ):
        return "Укажите начало, окончание программы и окончание регистрации."
    errors = program_date_errors(
        {field: getattr(program, field) for field in DATE_FIELDS}, require_complete=True
    )
    if errors:
        return next(iter(errors.values()))
    if program.datetime_registration_ends <= timezone.now():
        return "Окончание регистрации должно быть в будущем."
    return None


def _launch_cases(program, *, lock=False):
    if program.solution_storage_mode != "solution":
        field = get_program_case_field(program, for_update=lock)
        if not field:
            return [], False
        options = field.get_options_list()
        return options, bool(
            options
            and field.field_type == "select"
            and field.is_required
            and field.is_visible
            and field.show_filter
        )

    fields = program.fields.filter(
        Q(name=PROGRAM_CASE_FIELD_NAME) | Q(purpose="case")
    ).order_by("pk")
    if lock:
        fields = fields.select_for_update()
    options = [
        label
        for field in fields
        if field.field_type == "select" and field.is_required
        for label in field.get_options_list()
        if isinstance(label, str) and label.strip()
    ]
    return options, bool(options)


def readiness_data(program, *, lock_cases=False):
    cases, case_ready = _launch_cases(program, lock=lock_cases)
    page_ready = (
        program.name.strip() and unescape(strip_tags(program.description or "")).strip()
    )
    checks = [
        (
            "page",
            "Страница программы",
            "basic",
            None if page_ready else "Заполните название и описание программы.",
            "Название и описание сохранены.",
        ),
        ("dates", "Сроки", "dates", _date_problem(program), "Сроки сохранены."),
        (
            "registration",
            "Регистрация",
            "registration",
            _registration_problem(program),
            "Встроенная анкета опубликована."
            if native_published(program)
            else "Ссылка на форму регистрации сохранена.",
        ),
    ]
    if program.program_format == "case_championship":
        checks.append(
            (
                "cases",
                "Кейсы программы",
                "project-form",
                None if case_ready else "Добавьте и сохраните хотя бы один кейс.",
                "Кейсы сохранены.",
            )
        )
    registration_config = config_for(program)
    version = [
        registration_config.published_version if registration_config else 0,
        program.draft,
        program.solution_storage_mode,
        program.datetime_updated,
        cases,
        case_ready,
        *(getattr(program, field) for field in (*BASIC_FIELDS, *DATE_FIELDS)),
    ]
    revision = hashlib.sha256(
        json.dumps(version, default=str, sort_keys=True).encode()
    ).hexdigest()
    blockers = [
        {"code": code, "section": section, "detail": problem}
        for code, _, section, problem, _ in checks
        if problem
    ]
    origin = getattr(
        settings, "EXPERT_WORKSPACE_FRONTEND_URL", "https://app.procollab.ru"
    ).rstrip("/")
    return {
        "program": summary(program),
        "revision": revision,
        "checks": [
            {
                "code": code,
                "title": title,
                "section": section,
                "ready": not problem,
                "detail": problem or ready,
            }
            for code, title, section, problem, ready in checks
        ],
        "blockers": blockers,
        "warnings": ["Критерии и экспертов можно настроить после публикации."]
        if program.is_competitive
        else [],
        "can_publish": program.draft and not blockers,
        "links": {
            "program": f"{origin}/office/program/{program.pk}",
            "registration": None if program.draft else public_link(program),
        },
    }


def readiness(pk, user):
    return readiness_data(managed_program(pk, user))


def preview_program(pk, user, request):
    from partner_programs.serializers.programs import PartnerProgramForMemberSerializer

    program = managed_program(pk, user)
    data = PartnerProgramForMemberSerializer(program, context={"request": request}).data
    cases, _ = _launch_cases(program)
    participant = {
        "case_provided": bool(cases),
        "case_name": None,
        "stage": "none" if program.is_competitive else "not_applicable",
        "submission_open": program.is_project_submission_open(),
    }
    preview_details = {
        "preview_widget": {
            "program_id": program.pk,
            "role": "participant",
            "storage_mode": program.solution_storage_mode,
            "is_competitive": program.is_competitive,
            "participant": participant,
        },
    }
    if program.solution_storage_mode == "solution":
        from partner_programs.solution_api import context_data

        solution = context_data(program, user, preview_participant=True)
        participant["application"] = None
        preview_details.update(
            solution_action_available=solution["can_create"],
            solution_action_blocked_reason=solution["blocked_reason"],
        )
    else:
        participant["participant_project"] = None
    return {
        **preview_details,
        "solution_storage_mode": program.solution_storage_mode,
        **data,
        "preview": True,
        "draft": program.draft,
        "is_user_member": True,
        "is_user_manager": False,
        "is_user_expert": False,
        "current_project_application": None,
        "is_competitive": program.is_competitive,
        **{
            field: getattr(program, field)
            for field in (
                *DATE_FIELDS,
                "program_format",
                "image_framing",
                "mobile_cover_image_address",
                "landing_url",
            )
        },
    }


@transaction.atomic
def publish_program(pk, user, revision):
    program = managed_program(pk, user, lock=True)
    state = readiness_data(program, lock_cases=True)
    if not program.draft:
        return state
    if revision != state["revision"]:
        raise WorkspaceConflict(
            "stale_program_launch", "Настройки изменились. Обновите проверку готовности."
        )
    if state["blockers"]:
        raise ValidationError(
            {
                "code": "program_not_ready",
                "detail": "Завершите обязательные настройки программы.",
                "blockers": state["blockers"],
            }
        )
    program.draft = False
    program.launch_managed = True
    program.save(update_fields=["draft", "launch_managed", "datetime_updated"])
    return readiness_data(program)


@transaction.atomic
def return_to_draft(pk, user, expected_updated_at):
    program = managed_program(pk, user, lock=True)
    if program.draft and program.launch_managed:
        return program
    revision_check(program, expected_updated_at)
    program.draft = True
    program.launch_managed = True
    program.save(update_fields=["draft", "launch_managed", "datetime_updated"])
    return program
