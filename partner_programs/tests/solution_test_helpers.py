from django.contrib.auth.models import Permission
from django.utils import timezone

from partner_programs.models import PartnerProgramProject
from partner_programs.tests.helpers import create_project

from partner_programs.tests.helpers import create_user as create_unactivated_user


def create_user(**overrides):
    """Use active accounts and production grant checks in inherited Solution scenarios."""
    overrides.setdefault("is_active", True)
    user = create_unactivated_user(**overrides)
    if user.is_staff and not user.is_superuser:
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label="partner_programs", codename="change_partnerprogram")
        )
    return user


def create_program_project(program, *, project=None, submitted=False):
    """Build readable historical legacy links that predate Solution mode."""
    link = PartnerProgramProject(
        partner_program=program, project=project or create_project(), submitted=submitted,
        datetime_submitted=timezone.now() if submitted else None,
    )
    PartnerProgramProject.objects.bulk_create([link])
    return link
