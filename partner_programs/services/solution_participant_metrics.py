"""Participant metrics derived from registrations and active Solution membership."""

from django.db.models import Count, Min, Q
from django.db.models.functions import Trim

from partner_programs.models import PartnerProgramUserProfile
from partner_programs.solution_participants import participant_profiles


def _without_team_filter():
    """Общий предикат уникального участника без команды для счётчика и списка."""
    return Q(
        user_id__isnull=False,
        is_project_leader=False,
        is_project_collaborator=False,
    )


def _visited_participant_filter():
    """Зарегистрированный пользователь с активностью или входом на платформу."""
    return Q(user_id__isnull=False) & (
        Q(user__last_activity__isnull=False) | Q(user__last_login__isnull=False)
    )


def _without_visit_filter():
    """Оба свидетельства посещения отсутствуют; онбординг не учитывается."""
    return Q(
        user_id__isnull=False,
        user__last_activity__isnull=True,
        user__last_login__isnull=True,
    )


def _without_onboarding_filter():
    """Незавершённый онбординг у существующего пользователя программы."""
    return Q(user_id__isnull=False, user__onboarding_stage__isnull=False)


def participants_without_team_rows(program_id):
    return (
        participant_profiles(program_id)
        .filter(_without_team_filter())
        .order_by()
        .values("user_id", "user__first_name", "user__last_name", "user__avatar", "user__city")
        .annotate(registered_at=Min("datetime_created"))
    )


def _get_participant_metrics(program_id: int) -> dict[str, int]:
    profiles = participant_profiles(program_id)
    participant_filter = Q(user_id__isnull=False)
    team_filter = Q(is_project_leader=True) | Q(is_project_collaborator=True)

    return profiles.aggregate(
        registrations=Count("id"),
        unique_participants=Count(
            "user_id",
            filter=participant_filter,
            distinct=True,
        ),
        visited_participants=Count(
            "user_id", filter=_visited_participant_filter(), distinct=True
        ),
        without_visit=Count("user_id", filter=_without_visit_filter(), distinct=True),
        onboarded_participants=Count(
            "user_id",
            filter=participant_filter & Q(user__onboarding_stage__isnull=True),
            distinct=True,
        ),
        without_onboarding=Count(
            "user_id",
            filter=_without_onboarding_filter(),
            distinct=True,
        ),
        with_team=Count(
            "user_id",
            filter=participant_filter & team_filter,
            distinct=True,
        ),
        without_team=Count(
            "user_id",
            filter=_without_team_filter(),
            distinct=True,
        ),
        project_creators=Count(
            "user_id",
            filter=participant_filter & Q(is_project_leader=True),
            distinct=True,
        ),
        submitted_project_creators=Count(
            "user_id",
            filter=participant_filter & Q(is_submitted_project_leader=True),
            distinct=True,
        ),
    )


def _get_participant_regions(program_id: int) -> list[dict]:
    return list(
        PartnerProgramUserProfile.objects.filter(
            partner_program_id=program_id,
            user_id__isnull=False,
            user__city__isnull=False,
        )
        .annotate(name=Trim("user__city"))
        .exclude(name="")
        .values("name")
        .annotate(count=Count("user_id", distinct=True))
        .order_by("-count", "name")
    )
