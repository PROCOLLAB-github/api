"""Program membership, team limits and submitted project protection."""

from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from partner_programs.models import PartnerProgram, PartnerProgramUserProfile
from projects.models import Collaborator, Project
from projects.team_errors import TeamError

FROZEN_SUBMISSION = Q(submitted=True, partner_program__is_competitive=True)
FROZEN_SUBMISSION_MESSAGE = "Проект зафиксирован после сдачи в программу."


def is_frozen_submission(project):
    return project.pk is not None and project.program_links.filter(FROZEN_SUBMISSION).exists()


def require_editable_submission(project):
    if is_frozen_submission(project):
        raise PermissionDenied(FROZEN_SUBMISSION_MESSAGE)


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


def legacy_project_admission_programs(project_id):
    return PartnerProgram.objects.filter(
        Q(solution_storage_mode="solution") | Q(is_competitive=True),
        program_projects__project_id=project_id,
    ).order_by("pk")


def lock_legacy_project_admission_programs(project_id):
    programs = legacy_project_admission_programs(project_id)
    if programs.exists():
        Project.objects.select_for_update().filter(pk=project_id).first()
        return list(programs.select_for_update(of=("self",)))
    return ()


def validate_legacy_project_admission(project, user_ids, *, lock=True):
    from partner_programs.project_team_policy import project_member_ids

    programs = (
        lock_legacy_project_admission_programs(project.pk)
        if lock
        else legacy_project_admission_programs(project.pk)
    )
    for program in programs:
        validate_program_users(
            program, project_id=project.pk, user_ids=user_ids, lock=lock
        )
        validate_max_size(program, project_member_ids(project) | set(user_ids))


def actionable_users(project, users):
    from partner_programs.solution_models import ProgramSolution, ProgramSolutionMember

    programs = list(legacy_project_admission_programs(project.pk))
    if not programs:
        return users
    for program in programs:
        users = users.filter(partner_program_profiles__partner_program=program)
        users = users.exclude(pk=project.leader_id).exclude(
            pk__in=project.collaborator_set.values("user_id")
        )
        if has_active_exclusivity(program):
            solutions = ProgramSolution.objects.filter(program=program)
            members = ProgramSolutionMember.objects.filter(solution__in=solutions)
            other_projects = Project.objects.filter(
                program_links__partner_program=program
            ).exclude(pk=project.pk)
            users = users.exclude(
                Q(pk__in=solutions.values("captain_id"))
                | Q(pk__in=members.values("user_id"))
                | Q(pk__in=other_projects.values("leader_id"))
                | Q(pk__in=Collaborator.objects.filter(
                    project__in=other_projects
                ).values("user_id"))
            )
    return users.distinct()


def validate_max_size(program, user_ids):
    if (
        program.is_competitive
        and program.legacy_team_max_size is not None
        and len(user_ids) > program.legacy_team_max_size
    ):
        raise TeamError(
            "team_max_size",
            f"Максимальный размер команды — {program.legacy_team_max_size}. "
            "Ожидающие приглашения резервируют места.",
        )
