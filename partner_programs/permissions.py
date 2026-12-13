from functools import wraps

from django.conf import settings
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import BasePermission, SAFE_METHODS

from partner_programs.models import (
    Application,
    PartnerProgram,
    Submission,
    Team,
    TeamMember,
)


PROGRAM_CREATION_PERMISSION = "partner_programs.add_partnerprogram"


def can_create_program(user) -> bool:
    return bool(
        user and user.is_authenticated and user.has_perm(PROGRAM_CREATION_PERMISSION)
    )


def require_create_program(user):
    if not can_create_program(user):
        raise PermissionDenied("Администратор еще не выдал вам право создания программ.")


class CanCreateProgram(BasePermission):
    def has_permission(self, request, view):
        require_create_program(request.user)
        return True


def active_programs(queryset):
    if not settings.PROGRAM_SOLUTIONS_ENABLED:
        return queryset.exclude(solution_storage_mode="solution")
    return queryset


class SolutionFlowEnabled(BasePermission):
    def has_permission(self, request, view):
        if not settings.PROGRAM_SOLUTIONS_ENABLED:
            raise NotFound()
        return True


class ProgramDraftVisibility(BasePermission):
    """One boundary for every program route, after DRF authentication."""

    def has_permission(self, request, view):
        from partner_programs.models import PartnerProgramProject

        if "partner-program-projects/" in request.path:
            link = (
                PartnerProgramProject.objects.select_related("partner_program", "project")
                .filter(pk=view.kwargs.get("pk"))
                .first()
            )
            view.visibility_program_link = link
            program = link.partner_program if link else None
        else:
            pk = view.kwargs.get("partnerprogram_pk") or view.kwargs.get("pk")
            program = PartnerProgram.objects.filter(pk=pk).first() if isinstance(pk, int) and 0 < pk < 2**63 else None
        # Reuse this read in read-only views, never for transactional writes.
        view.visibility_program = program
        if (
            program
            and program.solution_storage_mode == "solution"
            and not settings.PROGRAM_SOLUTIONS_ENABLED
        ):
            setattr(
                getattr(request, "_request", request), "_program_draft_response", True
            )
            raise NotFound()
        if program is None or not program.draft:
            return True
        setattr(getattr(request, "_request", request), "_program_draft_response", True)
        if not can_manage_program(request.user, program):
            raise NotFound()
        if request.method not in SAFE_METHODS and not (
            "/management/" in request.path or "/news/" in request.path
        ):
            # Previewing a draft never enrolls, views, likes or creates a solution.
            raise NotFound()
        return True


def program_view(view_class, **kwargs):
    view = view_class.as_view(
        permission_classes=[ProgramDraftVisibility, *view_class.permission_classes],
        **kwargs,
    )

    @wraps(view)
    def dispatch(request, *args, **view_kwargs):
        response = view(request, *args, **view_kwargs)
        if getattr(request, "_program_draft_response", False):
            response["Cache-Control"] = "private, no-store"
        return response

    return dispatch


def can_manage_program(user, program: PartnerProgram) -> bool:
    from partner_programs.services.evaluation_access import is_evaluation_manager

    return bool(user and is_evaluation_manager(user, program))


def manageable_solution_programs(user):
    from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP

    programs = PartnerProgram.objects.filter(solution_storage_mode="solution")
    if not settings.PROGRAM_SOLUTIONS_ENABLED or not user.is_authenticated or not user.is_active:
        return programs.none()
    if user.is_superuser or (
        user.is_staff and user.has_perm("partner_programs.change_partnerprogram")
        and not user.groups.filter(name=SCOPED_ADMIN_GROUP).exists()
    ):
        return programs
    return programs.filter(managers=user)


def _is_authenticated(user) -> bool:
    return bool(user and user.is_authenticated)


def _is_staff(user) -> bool:
    return _is_authenticated(user) and bool(user.is_staff or user.is_superuser)


def is_application_owner(user, application: Application) -> bool:
    """Проверяет, является ли пользователь текущим владельцем заявки."""
    return _is_authenticated(user) and application.user_id == user.pk


def is_team_captain(user, team: Team) -> bool:
    """Проверяет, является ли пользователь текущим капитаном команды."""
    return _is_authenticated(user) and team.captain_id == user.pk


def is_accepted_team_member(user, team: Team) -> bool:
    """Учитывает только активное принятое членство, а не историю состава."""
    if not _is_authenticated(user):
        return False
    return TeamMember.objects.filter(
        team=team,
        user=user,
        status=TeamMember.STATUS_ACCEPTED,
    ).exists()


def is_program_manager(user, program: PartnerProgram) -> bool:
    """Проверяет membership пользователя в managers конкретной программы."""
    return _is_authenticated(user) and program.is_manager(user)


def can_view_application(user, application: Application) -> bool:
    """Разрешает чтение владельцу, accepted-команде, менеджеру и staff."""
    if _is_staff(user) or is_application_owner(user, application):
        return True
    if is_program_manager(user, application.program):
        return True
    try:
        team = application.team
    except Team.DoesNotExist:
        return False
    return is_accepted_team_member(user, team)


def can_edit_application(user, application: Application) -> bool:
    """Ограничивает изменения владельцем/капитаном и staff."""
    return _is_staff(user) or is_application_owner(user, application)


def can_view_team(user, team: Team) -> bool:
    """Разрешает чтение accepted-составу, менеджеру программы и staff."""
    return (
        _is_staff(user)
        or is_program_manager(user, team.application.program)
        or is_accepted_team_member(user, team)
    )


def can_manage_team(user, team: Team) -> bool:
    """Ограничивает управление текущим капитаном и staff."""
    return _is_staff(user) or is_team_captain(user, team)


def can_view_submission(user, submission: Submission) -> bool:
    """Наследует read-доступ Submission от связанной Application."""
    return can_view_application(user, submission.application)


def can_edit_submission(user, submission: Submission) -> bool:
    """Оставляет mutation Submission владельцу заявки и staff."""
    return can_edit_application(user, submission.application)


class IsProjectLeader(BasePermission):
    def has_object_permission(self, request, view, obj):
        return obj.project.leader == request.user


class IsExpertOrManagerOfProgram(BasePermission):
    """
    Доступ разрешён только экспертам и менеджерам конкретной программы.
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        program_id = view.kwargs.get("pk")
        if not program_id:
            return False

        try:
            program = PartnerProgram.objects.get(pk=program_id)
        except PartnerProgram.DoesNotExist:
            return False

        if program.is_manager(request.user):
            return True

        return program.experts.filter(user=request.user).exists()


class IsAdminOrManagerOfProgram(BasePermission):
    """
    Доступ разрешён только админам и менеджерам конкретной программы.
    """

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        if getattr(user, "is_staff", False) or getattr(user, "is_superuser", False):
            return True

        program = getattr(view, "program", None)
        if program is None:
            program_id = view.kwargs.get("pk") or view.kwargs.get("program_id")
            if not program_id:
                return False

            try:
                program = PartnerProgram.objects.get(pk=program_id)
            except PartnerProgram.DoesNotExist:
                return False

        return program.is_manager(user)


class IsAdminOrManagerOrExpertOfProgram(IsAdminOrManagerOfProgram):
    """Filter-schema read access; do not use for manager mutation endpoints."""

    def has_permission(self, request, view):
        if super().has_permission(request, view):
            return True
        if not _is_authenticated(request.user):
            return False
        program_id = view.kwargs.get("pk") or view.kwargs.get("program_id")
        return PartnerProgram.objects.filter(
            pk=program_id, experts__user_id=request.user.pk
        ).exists()
