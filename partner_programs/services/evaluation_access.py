from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied

from partner_programs.models import PartnerProgram
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP


def _can_manage_all_programs(user):
    return user.is_superuser or (
        user.is_staff
        and user.has_perm("partner_programs.change_partnerprogram")
        and not user.groups.filter(name=SCOPED_ADMIN_GROUP).exists()
    )


def is_evaluation_manager(user, program):
    if not user.is_authenticated or not user.is_active:
        return False
    return _can_manage_all_programs(user) or program.is_manager(user)


def manageable_programs(user, queryset):
    if not user.is_authenticated or not user.is_active:
        return queryset.none()
    if _can_manage_all_programs(user):
        return queryset
    return queryset.filter(managers=user)


def managed_program(pk, user, *, lock=False):
    programs = PartnerProgram.objects.all()
    if lock:
        programs = programs.select_for_update()
    program = get_object_or_404(programs, pk=pk)
    if not is_evaluation_manager(user, program):
        raise PermissionDenied("У вас нет доступа к оцениванию этой программы.")
    return program


def person_name(user):
    return (
        " ".join(filter(None, (user.first_name, user.last_name, user.patronymic)))
        or "Без имени"
    )
