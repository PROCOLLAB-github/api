"""Change the case of one legacy project link with an explicit impact preview."""

import hashlib
import json
import logging

from django.core import signing
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import person_name
from partner_programs.services.program_launch import managed_program
from project_rates.models import ProjectExpertAssignment, ProjectScore
from project_rates.workspace import eligible

logger = logging.getLogger(__name__)
SIGNING_SALT = "organizer-project-case-v1"
PREVIEW_MAX_AGE = 600


class StaleCaseChange(APIException):
    status_code = 409
    default_detail = (
        "Данные проекта изменились или подтверждение устарело. Проверьте последствия ещё раз."
    )
    default_code = "stale_project_case_change"


def _project_link(program, link_id, *, lock=False):
    links = program.program_projects.all()
    if lock:
        links = links.select_for_update()
    return get_object_or_404(links, pk=link_id)


def _case_value(link, field):
    return link.field_values.filter(field=field).first() if field else None


def case_settings(program_id, link_id, actor):
    program = managed_program(program_id, actor)
    link = _project_link(program, link_id)
    field = get_program_case_field(program)
    value = _case_value(link, field)
    return {
        "current_case": value.value_text if value else None,
        "case_options": field.get_options_list() if field else [],
        "project_name": link.project.name or "Проект без названия",
    }


def _preview_context(program, link, field, target):
    value = _case_value(link, field)
    current = value.value_text if value else None
    if not field or target not in field.get_options_list():
        raise ValidationError({"detail": "Выберите кейс из списка этой программы."})
    if current == target:
        raise ValidationError({"detail": "Выберите другой кейс."})

    scores = list(
        ProjectScore.objects.filter(project_id=link.project_id, criteria__partner_program=program)
        .order_by("pk")
        .values_list("pk", "user_id", "criteria_id", "value")
    )
    scored_users = {row[1] for row in scores}
    assignments = list(
        program.project_expert_assignments.filter(project_id=link.project_id)
        .select_related("expert__user")
        .order_by("pk")
    )
    scopes = {
        scope.expert_id: scope
        for scope in program.expert_case_scopes.filter(
            expert_id__in=[row.expert_id for row in assignments]
        )
    }
    removed = [
        row
        for row in assignments
        if row.expert.user_id not in scored_users
        and not eligible(scopes.get(row.expert_id), target)
    ]
    removed_names = [person_name(row.expert.user) for row in removed]
    state = [
        field.pk,
        field.get_options_list(),
        [value.pk, current] if value else None,
        link.submitted,
        scores,
        [(row.pk, row.expert_id, row.expert.user_id) for row in assignments],
        [(row.pk, name) for row, name in zip(removed, removed_names)],
    ]
    fingerprint = hashlib.sha256(json.dumps(state, ensure_ascii=False).encode()).hexdigest()
    impact = {
        "current_case": current,
        "case_name": target,
        "score_count": len(scores),
        "kept_assignments_count": len(assignments) - len(removed),
        "removed_assignments_count": len(removed),
        "removed_experts": removed_names,
    }
    return impact, fingerprint, [row.pk for row in removed]


def _proof(program, link, actor, target):
    return {
        "program_id": program.pk,
        "link_id": link.pk,
        "actor_id": actor.pk,
        "case_name": target,
    }


def preview_case_change(program_id, link_id, actor, target):
    program = managed_program(program_id, actor)
    link = _project_link(program, link_id)
    field = get_program_case_field(program)
    impact, fingerprint, _ = _preview_context(program, link, field, target)
    return {
        **impact,
        "preview_token": signing.dumps(
            {**_proof(program, link, actor, target), "state": fingerprint},
            salt=SIGNING_SALT,
        ),
    }


@transaction.atomic
def apply_case_change(program_id, link_id, actor, target, token):
    # The program lock serializes changes with score submission and distribution.
    # Link then field follows the lock order of participant writes and submission.
    program = managed_program(program_id, actor, lock=True)
    link = _project_link(program, link_id, lock=True)
    field = get_program_case_field(program, for_update=True)
    try:
        proof = signing.loads(token, salt=SIGNING_SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature as error:
        raise StaleCaseChange() from error
    if any(proof.get(key) != value for key, value in _proof(program, link, actor, target).items()):
        raise StaleCaseChange()
    try:
        _, fingerprint, removed = _preview_context(program, link, field, target)
    except ValidationError as error:
        raise StaleCaseChange() from error
    if proof.get("state") != fingerprint:
        raise StaleCaseChange()

    # An organizer may update the reserved case after submission. The ordinary
    # participant write path still freezes submitted answers.
    values = link.field_values.filter(field=field)
    if not values.update(value_text=target):
        PartnerProgramFieldValue.objects.bulk_create(
            [PartnerProgramFieldValue(program_project=link, field=field, value_text=target)]
        )
    removals = list(
        ProjectExpertAssignment.objects.select_for_update(of=("self",))
        .filter(partner_program=program, project_id=link.project_id, pk__in=removed)
        .select_related("expert")
        .order_by("pk")
    )
    if len(removals) != len(removed):
        raise StaleCaseChange()
    try:
        for assignment in removals:
            assignment.delete()
    except ModelValidationError as error:
        raise StaleCaseChange() from error
    program.program_projects.filter(pk=link.pk).update(datetime_updated=timezone.now())
    logger.info(
        "Changed project case program=%s link=%s actor=%s removed_assignments=%s",
        program.pk,
        link.pk,
        actor.pk,
        len(removed),
    )
    return {"case_name": target}
