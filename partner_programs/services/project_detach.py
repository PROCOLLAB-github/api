"""Remove one legacy project link while retaining the project and its scores."""

import hashlib
import json
import logging

from django.core import signing
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import APIException

from partner_programs.models import PartnerProgramUserProfile
from partner_programs.services.evaluation_access import person_name
from partner_programs.services.program_launch import managed_program
from project_rates.models import ProjectScore
from project_rates.project_scoring import has_required_submission
from projects.models import Project

logger = logging.getLogger(__name__)
SIGNING_SALT = "organizer-project-detach-v1"
PREVIEW_MAX_AGE = 600


class StaleDetachPreview(APIException):
    status_code = 409
    default_detail = (
        "Данные проекта изменились или подтверждение устарело. Проверьте последствия ещё раз."
    )
    default_code = "stale_project_detach_preview"


def _project_link(program, link_id, *, lock=False):
    if program.solution_storage_mode == "solution":
        raise StaleDetachPreview(
            "Управляйте отзывом через реестр заявок этой программы.",
            code="solution_mode",
        )
    links = program.program_projects.all()
    if lock:
        links = links.select_for_update()
    else:
        links = links.select_related("project")
    try:
        return links.get(pk=link_id)
    except links.model.DoesNotExist as error:
        raise Http404("Проект не найден в этой программе.") from error


def _legacy_profiles(program, project_id):
    return PartnerProgramUserProfile.objects.filter(partner_program=program, project_id=project_id)


def _snapshot(program, link, project, actor):
    assignments = list(
        program.project_expert_assignments.filter(project_id=project.pk)
        .select_related("expert__user")
        .order_by("pk")
    )
    scores = list(
        ProjectScore.objects.filter(project_id=project.pk, criteria__partner_program=program)
        .order_by("pk")
        .values_list("pk", "user_id", "criteria_id", "value")
    )
    answers = list(link.field_values.order_by("pk").values_list("pk", "field_id", "value_text"))
    profile_ids = list(
        _legacy_profiles(program, project.pk).order_by("pk").values_list("pk", flat=True)
    )
    impact = {
        "project_name": project.name or "Проект без названия",
        "removed_assignments_count": len(assignments),
        "removed_experts": [person_name(row.expert.user) for row in assignments],
        "score_count": len(scores),
        "in_ranking": not project.draft and has_required_submission(program, link.submitted),
        "field_value_count": len(answers),
    }
    state = [
        project.pk,
        link.datetime_updated.isoformat(),
        impact,
        [(row.pk, row.expert_id, row.expert.user_id) for row in assignments],
        scores,
        answers,
        profile_ids,
    ]
    signature = hashlib.sha256(json.dumps(state, ensure_ascii=False).encode()).hexdigest()
    proof = {"program": program.pk, "link": link.pk, "actor": actor.pk, "state": signature}
    return impact, proof, [row.pk for row in assignments], profile_ids


def preview_detach(program_id, link_id, actor):
    program = managed_program(program_id, actor)
    link = _project_link(program, link_id)
    impact, proof, _, _ = _snapshot(program, link, link.project, actor)
    return {**impact, "preview_token": signing.dumps(proof, salt=SIGNING_SALT)}


def detach_links(program, *, link_ids, project_ids, assignment_ids, profile_ids):
    """Remove only these program links and assignments, retaining projects and scores."""
    program.partner_program_profiles.filter(project_id__in=project_ids, pk__in=profile_ids).update(
        project=None
    )
    # ProjectScore belongs to the project and criterion, including when its
    # expert assignment is removed as part of unlinking.
    program.project_expert_assignments.filter(
        project_id__in=project_ids, pk__in=assignment_ids
    ).delete()
    program.program_projects.filter(project_id__in=project_ids, pk__in=link_ids).delete()


@transaction.atomic
def apply_detach(program_id, link_id, actor, token):
    program = managed_program(program_id, actor)
    reference = _project_link(program, link_id)
    # Follow legacy invitation and project submission lock order. The program
    # lock serializes changes with score submission and expert distribution.
    project = get_object_or_404(
        Project.objects.select_for_update(no_key=True), pk=reference.project_id
    )
    program = managed_program(program_id, actor, lock=True)
    link = _project_link(program, link_id, lock=True)

    try:
        proof = signing.loads(token, salt=SIGNING_SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature as error:
        raise StaleDetachPreview() from error

    _, current_proof, assignment_ids, profile_ids = _snapshot(program, link, project, actor)
    if current_proof != proof:
        raise StaleDetachPreview()

    detach_links(
        program,
        link_ids=[link.pk],
        project_ids=[project.pk],
        assignment_ids=assignment_ids,
        profile_ids=profile_ids,
    )
    logger.info(
        "Organizer detached project program=%s link=%s project=%s actor=%s removed_assignments=%s",
        program.pk,
        link_id,
        project.pk,
        actor.pk,
        len(assignment_ids),
    )
    return {"detached": True}
