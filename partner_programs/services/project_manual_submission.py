"""Preview and confirm an organizer submission of a single existing project link."""

import hashlib
import json
import logging

from django.core import signing
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from partner_programs.constants import PROGRAM_CASE_FIELD_NAME
from partner_programs.models import PartnerProgramUserProfile
from partner_programs.project_team_policy import team_submission_error
from partner_programs.serializers.fields import PartnerProgramFieldValueUpdateSerializer
from partner_programs.services.case_fields import validate_case_value
from partner_programs.services.program_launch import managed_program
from partner_programs.services.project_fields import mark_program_link_submitted
from projects.models import Collaborator, Project

logger = logging.getLogger(__name__)
SIGNING_SALT = "organizer-project-submit-v1"
PREVIEW_MAX_AGE = 600


class StaleSubmissionPreview(APIException):
    status_code = 409
    default_detail = (
        "Данные проекта изменились или подтверждение устарело. Проверьте проект ещё раз."
    )
    default_code = "stale_project_submission"


def _field_checks(fields, values):
    checks, errors = [], []
    validator = PartnerProgramFieldValueUpdateSerializer()
    for field in fields:
        value = values.get(field.pk)
        is_case = field.name == PROGRAM_CASE_FIELD_NAME
        if not (field.is_required or is_case):
            continue
        error = ""
        if is_case:
            try:
                validate_case_value(field, value)
            except ModelValidationError as exc:
                error = exc.messages[0]
        elif not (value or "").strip():
            error = f"Заполните поле «{field.label}»."
        else:
            try:
                validator.validate({"field": field, "value_text": value})
            except ValidationError:
                error = f"Проверьте значение поля «{field.label}»."
        checks.append({"label": field.label, "ready": not error})
        if error:
            errors.append(error)
    return checks, errors


def _team_state(program, link, now, *, lock):
    collaborators = Collaborator.objects.filter(project_id=link.project_id).order_by("pk")
    if lock:
        collaborators = collaborators.select_for_update()
    members = {link.project.leader_id, *collaborators.values_list("user_id", flat=True)}
    profiles = PartnerProgramUserProfile.objects.filter(
        partner_program=program, user_id__in=members
    ).order_by("pk")
    if lock:
        profiles = profiles.select_for_update()
    registered = set(profiles.values_list("user_id", flat=True))
    size_error = team_submission_error(program, len(members))
    errors = [size_error] if size_error else []
    if members - registered:
        errors.append(
            "Каждый участник команды, включая лидера, должен быть зарегистрирован в программе."
        )
    if program.is_competitive and program.datetime_finished and program.datetime_finished > now:
        conflicts = (
            Project.objects.filter(program_links__partner_program=program)
            .exclude(pk=link.project_id)
            .filter(Q(leader_id__in=members) | Q(collaborator__user_id__in=members))
            .exists()
        )
        if conflicts:
            errors.append("Участник команды уже состоит в другой команде этой программы.")
    return members, errors


def _summary(program, link, *, lock=False):
    fields = program.fields.order_by("pk")
    if lock:
        fields = fields.select_for_update()
    fields = list(fields)
    values = dict(link.field_values.values_list("field_id", "value_text"))
    checks, field_errors = _field_checks(fields, values)
    now = timezone.now()
    members, team_errors = _team_state(program, link, now, lock=lock)
    deadline = program.get_project_submission_deadline()
    late = deadline is not None and deadline < now
    errors = []
    if not program.is_competitive:
        errors.append("Ручная сдача доступна в конкурсных программах.")
    if program.launch_managed and program.draft:
        errors.append("Опубликуйте программу перед сдачей проекта.")
    if link.project.draft:
        errors.append("Проект в черновике. Сначала команда должна закончить его оформление.")
    errors += field_errors + team_errors

    result = {
        "project_name": link.project.name or "Проект без названия",
        "submitted": link.submitted,
        "submitted_at": link.datetime_submitted,
        "deadline": deadline,
        "after_deadline": late,
        "team_size": len(members),
        "team_eligible": not team_errors,
        "required_fields": checks,
        "errors": [] if link.submitted else errors,
        "can_submit": not link.submitted and not errors,
    }
    state = [
        link.project_id,
        result["project_name"],
        program.is_competitive,
        program.draft,
        program.launch_managed,
        link.project.draft,
        deadline.isoformat() if deadline else None,
        late,
        sorted(members),
        program.legacy_team_min_size,
        program.legacy_team_max_size,
        [
            [field.pk, field.name, field.label, field.field_type, field.is_required, field.options]
            for field in fields
        ],
        sorted(values.items()),
        errors,
    ]
    signature = hashlib.sha256(json.dumps(state, ensure_ascii=False).encode()).hexdigest()
    return result, signature


def _proof(program_id, link_id, actor, state):
    return {"program": program_id, "link": link_id, "actor": actor.pk, "state": state}


def preview_manual_submission(program_id, link_id, actor):
    program = managed_program(program_id, actor)
    link = get_object_or_404(program.program_projects.select_related("project"), pk=link_id)
    data, state = _summary(program, link)
    data["preview_token"] = (
        signing.dumps(_proof(program.pk, link.pk, actor, state), salt=SIGNING_SALT)
        if data["can_submit"]
        else None
    )
    return data


@transaction.atomic
def apply_manual_submission(program_id, link_id, actor, token):
    program = managed_program(program_id, actor)
    reference = get_object_or_404(program.program_projects, pk=link_id)
    # Legacy invitation writes use the project lock. Lock the program, link and
    # definitions in the same order used by program management and answer writes.
    project = get_object_or_404(
        Project.objects.select_for_update(no_key=True), pk=reference.project_id
    )
    program = managed_program(program_id, actor, lock=True)
    link = get_object_or_404(
        program.program_projects.select_for_update(), pk=link_id, project=project
    )
    if link.submitted:
        return {
            "submitted": True,
            "submitted_at": link.datetime_submitted,
            "already_submitted": True,
        }

    try:
        proof = signing.loads(token, salt=SIGNING_SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature as exc:
        raise StaleSubmissionPreview() from exc
    data, state = _summary(program, link, lock=True)
    if proof != _proof(program.pk, link.pk, actor, state) or not data["can_submit"]:
        raise StaleSubmissionPreview()
    mark_program_link_submitted(link)
    logger.info(
        "Organizer submitted project program=%s link=%s actor=%s after_deadline=%s",
        program.pk,
        link.pk,
        actor.pk,
        data["after_deadline"],
    )
    return {"submitted": True, "submitted_at": link.datetime_submitted, "already_submitted": False}
