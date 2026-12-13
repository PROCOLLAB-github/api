"""Program membership and team limits shared by the separate solution flow."""

from django.utils import timezone

from partner_programs.models import PartnerProgram, PartnerProgramUserProfile
from projects.models import Collaborator, Project
from projects.team_errors import TeamError


def has_active_exclusivity(program):
    return (
        program.is_competitive
        and program.datetime_finished is not None
        and program.datetime_finished > timezone.now()
    )


def conflicting_team_users(program, *, project_id, user_ids, solution_id=None):
    if not has_active_exclusivity(program):
        return set()
    other_projects = Project.objects.filter(
        program_links__partner_program=program
    ).exclude(pk=project_id)
    from partner_programs.solution_models import ProgramSolution, ProgramSolutionMember

    other_solutions = ProgramSolution.objects.filter(program=program).exclude(
        pk=solution_id
    )
    return (
        set(
            other_projects.filter(leader_id__in=user_ids).values_list(
                "leader_id", flat=True
            )
        )
        | set(
            Collaborator.objects.filter(
                project__in=other_projects, user_id__in=user_ids
            ).values_list("user_id", flat=True)
        )
        | set(
            other_solutions.filter(captain_id__in=user_ids).values_list(
                "captain_id", flat=True
            )
        )
        | set(
            ProgramSolutionMember.objects.filter(
                solution__in=other_solutions, user_id__in=user_ids
            ).values_list("user_id", flat=True)
        )
    )


def validate_program_users(
    program, *, project_id, user_ids, lock=False, solution_id=None
):
    memberships = PartnerProgramUserProfile.objects.filter(
        partner_program=program, user_id__in=user_ids
    )
    if lock:
        memberships = memberships.select_for_update().order_by("pk")
    registered = set(memberships.values_list("user_id", flat=True))
    if set(user_ids) - registered:
        raise TeamError(
            "not_program_member",
            "Каждый участник команды должен быть зарегистрирован в программе.",
        )
    if conflicting_team_users(
        program, project_id=project_id, user_ids=user_ids, solution_id=solution_id
    ):
        raise TeamError(
            "already_in_program_team",
            "Пользователь уже состоит в другой команде этой программы.",
        )


def validate_legacy_admission_to_solution_program(project, user_ids):
    """The caller locks the legacy project before admitting participants."""
    programs = PartnerProgram.objects.select_for_update().filter(
        pk__in=project.program_links.values("partner_program_id"),
        solution_storage_mode="solution",
    ).order_by("pk")
    for program in programs:
        validate_program_users(program, project_id=project.pk, user_ids=user_ids, lock=True)


def validate_max_size(program, user_ids):
    if (
        program.is_competitive
        and program.legacy_team_max_size is not None
        and len(user_ids) > program.legacy_team_max_size
    ):
        raise TeamError(
            "team_max_size",
            f"Максимальный размер команды — {program.legacy_team_max_size}; ожидающие приглашения резервируют места.",
        )
