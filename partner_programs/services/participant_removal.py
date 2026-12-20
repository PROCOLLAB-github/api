"""Remove legacy program registrations after a program-scoped impact preview."""

import hashlib
import json
import logging
from collections import Counter, defaultdict

from django.core import signing
from django.db import transaction
from django.db.models import Q
from rest_framework.exceptions import APIException, ValidationError

from invites.models import Invite
from partner_programs.models import PartnerProgram, PartnerProgramFieldValue, PartnerProgramProject
from partner_programs.services.evaluation_access import managed_program
from partner_programs.services.program_registrations import (
    registration_participant_name,
    registration_queryset,
)
from partner_programs.services.project_detach import detach_links
from project_rates.models import ProjectScore
from project_rates.project_scoring import has_required_submission
from projects.models import Collaborator, Project

logger = logging.getLogger(__name__)
SIGNING_SALT = "organizer-registration-removal-v1"
PREVIEW_MAX_AGE = 600
MAX_REGISTRATIONS = 500
# Signed JSON includes up to 500 decimal BigAutoField ids, base64 encoded.
MAX_PREVIEW_TOKEN_LENGTH = 16_000
MAX_REGISTRATION_ID = (1 << 63) - 1


class RemovalConflict(APIException):
    status_code = 409
    default_detail = "Данные изменились или подтверждение устарело. Проверьте последствия ещё раз."
    default_code = "stale_registration_removal"


def _managed_legacy_program(program_id, actor):
    program = managed_program(program_id, actor)
    if program.solution_storage_mode == "solution":
        raise RemovalConflict(
            "Удалите регистрацию через список заявок этой программы.",
            code="solution_mode",
        )
    return program


def registration_ids(ids):
    if (
        not ids
        or len(ids) > MAX_REGISTRATIONS
        or len(set(ids)) != len(ids)
        or any(type(value) is not int or not 1 <= value <= MAX_REGISTRATION_ID for value in ids)
    ):
        raise ValidationError({"detail": f"Выберите до {MAX_REGISTRATIONS} разных регистраций одной программы."})
    return sorted(ids)


def _profiles(program, ids, *, lock=False):
    rows = registration_queryset().filter(partner_program=program, pk__in=ids).order_by("pk")
    if lock:
        rows = rows.select_for_update(of=("self",))
    profiles = list(rows)
    if len(profiles) != len(ids):
        raise RemovalConflict("Часть регистраций отсутствует в этой программе. Обновите список.")
    return profiles


def _links(program, user_ids):
    if not user_ids:
        return [], []
    membership = Collaborator.objects.filter(user_id__in=user_ids).values("project_id")
    invitations = Invite.objects.filter(user_id__in=user_ids).values("project_id")
    links = (
        program.program_projects.filter(
            Q(project__leader_id__in=user_ids)
            | Q(project_id__in=membership)
            | Q(project_id__in=invitations)
        )
        .select_related("project")
        .order_by("pk")
    )
    led, team = [], []
    for link in links:
        (led if link.project.leader_id in user_ids else team).append(link)

    # In production a project and its invitations can be shared by multiple
    # programs. Only a program-specific link can be removed from a shared project.
    if (
        team
        and PartnerProgramProject.objects.filter(project_id__in=[link.project_id for link in team])
        .exclude(partner_program=program)
        .exists()
    ):
        raise RemovalConflict(
            "Команда одного из проектов общая для нескольких программ. "
            "Выберите регистрации без участия в общей команде.",
            code="shared_project_team",
        )
    return led, team


def _user_ids(profiles):
    return {row.user_id for row in profiles if row.user_id is not None}


def _affected_projects(led, team):
    return {link.project_id for link in [*led, *team]}


def _snapshot(program, profiles, led, team, actor):
    led_ids = [link.project_id for link in led]
    team_ids = [link.project_id for link in team]
    led_link_ids = [link.pk for link in led]
    user_ids = _user_ids(profiles)
    memberships = list(
        Collaborator.objects.filter(project_id__in=team_ids, user_id__in=user_ids)
        .order_by("pk")
        .values_list("pk", "project_id", "user_id")
    )
    invitations = list(
        Invite.objects.filter(project_id__in=team_ids, user_id__in=user_ids)
        .order_by("pk")
        .values_list("pk", "project_id", "user_id", "is_accepted", "is_revoked", "datetime_updated")
    )
    assignments = list(
        program.project_expert_assignments.filter(project_id__in=led_ids)
        .order_by("pk")
        .values_list("pk", "project_id", "expert_id")
    )
    scores = list(
        ProjectScore.objects.filter(project_id__in=led_ids, criteria__partner_program=program)
        .order_by("pk")
        .values_list("pk", "project_id", "criteria_id", "user_id", "value")
    )
    fields = list(
        PartnerProgramFieldValue.objects.filter(program_project_id__in=led_link_ids)
        .order_by("pk")
        .values_list("pk", "program_project_id", "field_id", "value_text")
    )
    pointers = list(
        program.partner_program_profiles.filter(project_id__in=led_ids)
        .order_by("pk")
        .values_list("pk", "project_id")
    )
    field_counts = Counter(row[1] for row in fields)
    participants = [
        {"id": row.pk, "name": registration_participant_name(row)} for row in profiles
    ]
    selected = {
        row.user_id: participant
        for row, participant in zip(profiles, participants)
        if row.user_id is not None
    }
    members = defaultdict(list)
    for _, project_id, user_id in memberships:
        members[project_id].append(selected[user_id])
    invite_counts = Counter(row[1] for row in invitations)
    impact = {
        "participant_count": len(profiles),
        "participants": participants,
        "projects": [
            {
                "name": link.project.name or "Проект без названия",
                "in_ranking": not link.project.draft
                and has_required_submission(program, link.submitted),
                "field_value_count": field_counts[link.pk],
            }
            for link in led
        ],
        "team_changes": [
            {
                "name": link.project.name or "Проект без названия",
                "members_count": len(members[link.project_id]),
                "members": members[link.project_id],
                "submitted": link.submitted,
                "invitations_count": invite_counts[link.project_id],
            }
            for link in team
        ],
        "removed_assignments_count": len(assignments),
        "score_count": len(scores),
    }
    state = [
        impact,
        [
            (
                p.pk,
                p.user_id,
                p.project_id,
                p.datetime_updated.isoformat(),
                p.partner_program_data,
                p.registration_schema,
                p.registration_region,
            )
            for p in profiles
        ],
        [
            (link.pk, link.project_id, link.project.leader_id, link.datetime_updated.isoformat())
            for link in [*led, *team]
        ],
        memberships,
        [[*row[:-1], row[-1].isoformat()] for row in invitations],
        assignments,
        scores,
        fields,
        pointers,
    ]
    signature = hashlib.sha256(
        json.dumps(state, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    proof = {
        "program": program.pk,
        "actor": actor.pk,
        "ids": [p.pk for p in profiles],
        "state": signature,
    }
    mutations = {
        "link_ids": led_link_ids,
        "project_ids": led_ids,
        "assignment_ids": [row[0] for row in assignments],
        "profile_ids": [row[0] for row in pointers],
    }
    return (
        impact,
        proof,
        mutations,
        [row[0] for row in memberships],
        [row[0] for row in invitations],
    )


def preview_removal(program_id, actor, ids):
    program = _managed_legacy_program(program_id, actor)
    profiles = _profiles(program, registration_ids(ids))
    led, team = _links(program, _user_ids(profiles))
    impact, proof, _, _, _ = _snapshot(program, profiles, led, team, actor)
    return {**impact, "preview_token": signing.dumps(proof, salt=SIGNING_SALT)}


@transaction.atomic
def apply_removal(program_id, actor, ids, token):
    program = _managed_legacy_program(program_id, actor)
    ids = registration_ids(ids)
    try:
        proof = signing.loads(token, salt=SIGNING_SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature as error:
        raise RemovalConflict() from error
    if (
        not isinstance(proof, dict)
        or set(proof) != {"program", "actor", "ids", "state"}
        or (proof["program"], proof["actor"], proof["ids"]) != (program.pk, actor.pk, ids)
    ):
        raise RemovalConflict()

    profiles = _profiles(program, ids)
    led, team = _links(program, _user_ids(profiles))
    project_ids = _affected_projects(led, team)
    # The same project-first order used by invitations and project unlinking
    # permits a score's FK check while a competing scoring call owns the program.
    list(Project.objects.filter(pk__in=project_ids).select_for_update(no_key=True).order_by("pk"))
    related_links = PartnerProgramProject.objects.filter(project_id__in=project_ids)
    programs = set(related_links.values_list("partner_program_id", flat=True)) | {program.pk}
    list(PartnerProgram.objects.filter(pk__in=programs).select_for_update().order_by("pk"))
    program = _managed_legacy_program(program_id, actor)
    list(related_links.select_for_update().order_by("pk").values_list("pk", flat=True))
    profiles = _profiles(program, ids, lock=True)
    led, team = _links(program, _user_ids(profiles))
    if _affected_projects(led, team) != project_ids:
        raise RemovalConflict()
    _, current_proof, mutations, members, invitations = _snapshot(
        program, profiles, led, team, actor
    )
    if current_proof != proof:
        raise RemovalConflict()

    Collaborator.objects.filter(pk__in=members).delete()
    Invite.objects.filter(pk__in=invitations).delete()
    detach_links(program, **mutations)
    program.partner_program_profiles.filter(pk__in=ids).delete()
    logger.info(
        "Organizer removed registrations program=%s actor=%s registrations=%s project_links=%s",
        program.pk,
        actor.pk,
        ids,
        mutations["link_ids"],
    )
    return {"removed": len(ids)}
