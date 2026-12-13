from datetime import datetime, timezone as dt_timezone
from typing import TypedDict

from django.contrib.auth import get_user_model
from django.db.models import DateTimeField, Exists, F, OuterRef, Q, Value
from django.db.models.functions import Coalesce, Greatest

from partner_programs.models import (
    PartnerProgram,
    PartnerProgramProject,
    PartnerProgramUserProfile,
)
from projects.models import Collaborator

User = get_user_model()
MIN_ACTIVITY_DATETIME = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)


class CurrentProjectApplication(TypedDict):
    project_id: int
    program_link_id: int
    submitted: bool


def get_current_project_application(
    *, program_id: int, user_id: int
) -> CurrentProjectApplication | None:
    """Legacy leader-owned link in this program, not a production Application."""
    link = (
        PartnerProgramProject.objects.filter(
            partner_program_id=program_id,
            project__leader_id=user_id,
        )
        .annotate(program_link_id=F("pk"))
        .values("project_id", "program_link_id", "submitted")
        .order_by("pk")
        .first()
    )
    if link is None:
        return None

    return {
        "project_id": link["project_id"],
        "program_link_id": link["program_link_id"],
        "submitted": link["submitted"],
    }


def programs_with_submission_deadline_on(target_date):
    return PartnerProgram.objects.filter(
        Q(datetime_project_submission_ends__date=target_date)
        | Q(
            datetime_project_submission_ends__isnull=True,
            datetime_registration_ends__date=target_date,
        )
    )


def programs_with_registrations_on(target_date):
    return PartnerProgram.objects.filter(
        partner_program_profiles__datetime_created__date=target_date
    ).distinct()


def programs_with_registration_end_on(target_date):
    return PartnerProgram.objects.filter(datetime_registration_ends__date=target_date)


def _participant_profiles(program_id: int):
    return PartnerProgramUserProfile.objects.filter(
        partner_program_id=program_id, user__isnull=False
    )


def _inactive_program_users(user_ids, program_started_at):
    effective_last_seen = Greatest(
        Coalesce(
            "last_login",
            Value(MIN_ACTIVITY_DATETIME, output_field=DateTimeField()),
        ),
        Coalesce(
            "last_activity",
            Value(MIN_ACTIVITY_DATETIME, output_field=DateTimeField()),
        ),
    )
    return (
        User.objects.filter(id__in=user_ids)
        .annotate(effective_last_seen=effective_last_seen)
        .filter(effective_last_seen__lt=program_started_at)
        .distinct()
    )


def program_participants(program_id: int):
    user_ids = _participant_profiles(program_id).values_list("user_id", flat=True)
    return User.objects.filter(id__in=user_ids).distinct()


def program_participants_without_project(program_id: int):
    from partner_programs.solution_participants import participant_profiles, uses_solutions

    profiles = _participant_profiles(program_id)
    if uses_solutions(program_id):
        ids = participant_profiles(program_id, profiles).filter(
            is_project_leader=False, is_project_collaborator=False
        ).values_list("user_id", flat=True)
        return User.objects.filter(id__in=ids).distinct()
    leader_exists = Exists(
        PartnerProgramProject.objects.filter(
            partner_program_id=program_id,
            project__leader_id=OuterRef("user_id"),
        )
    )
    collab_exists = Exists(
        Collaborator.objects.filter(
            user_id=OuterRef("user_id"),
            project__program_links__partner_program_id=program_id,
        )
    )
    eligible_ids = (
        profiles.annotate(is_leader=leader_exists, is_collab=collab_exists)
        .filter(is_leader=False, is_collab=False)
        .values_list("user_id", flat=True)
    )
    return User.objects.filter(id__in=eligible_ids).distinct()


def program_participants_without_project_registered_on(program_id: int, target_date):
    from partner_programs.solution_participants import participant_profiles, uses_solutions

    profiles = _participant_profiles(program_id).filter(
        datetime_created__date=target_date
    )
    if uses_solutions(program_id):
        ids = participant_profiles(program_id, profiles).filter(
            is_project_leader=False, is_project_collaborator=False
        ).values_list("user_id", flat=True)
        return User.objects.filter(id__in=ids).distinct()
    leader_exists = Exists(
        PartnerProgramProject.objects.filter(
            partner_program_id=program_id,
            project__leader_id=OuterRef("user_id"),
        )
    )
    collab_exists = Exists(
        Collaborator.objects.filter(
            user_id=OuterRef("user_id"),
            project__program_links__partner_program_id=program_id,
        )
    )
    eligible_ids = (
        profiles.annotate(is_leader=leader_exists, is_collab=collab_exists)
        .filter(is_leader=False, is_collab=False)
        .values_list("user_id", flat=True)
    )
    return User.objects.filter(id__in=eligible_ids).distinct()


def program_participants_with_unsubmitted_project(program_id: int):
    from partner_programs.solution_models import ProgramSolution
    from partner_programs.solution_participants import uses_solutions

    if uses_solutions(program_id):
        draft = ProgramSolution.objects.filter(program_id=program_id, status="draft")
        ids = _participant_profiles(program_id).values_list("user_id", flat=True)
        return User.objects.filter(id__in=ids).filter(
            Q(id__in=draft.values("captain_id")) | Q(id__in=draft.values("members__user_id"))
        ).distinct()
    participant_ids = _participant_profiles(program_id).values_list(
        "user_id", flat=True
    )
    leader_ids = PartnerProgramProject.objects.filter(
        partner_program_id=program_id, submitted=False
    ).values_list("project__leader_id", flat=True)
    collab_ids = Collaborator.objects.filter(
        project__program_links__partner_program_id=program_id,
        project__program_links__submitted=False,
    ).values_list("user_id", flat=True)
    return User.objects.filter(id__in=participant_ids).filter(
        Q(id__in=leader_ids) | Q(id__in=collab_ids)
    ).distinct()


def program_participants_with_inactive_account(program_id: int, program_started_at):
    participant_ids = _participant_profiles(program_id).values_list("user_id", flat=True)
    return _inactive_program_users(participant_ids, program_started_at)


def program_participants_with_inactive_account_registered_on(
    program_id: int, target_date, program_started_at
):
    participant_ids = _participant_profiles(program_id).filter(
        datetime_created__date=target_date
    ).values_list("user_id", flat=True)
    return _inactive_program_users(participant_ids, program_started_at)
