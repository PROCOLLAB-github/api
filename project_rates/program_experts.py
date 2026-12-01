from django.db.models import Exists, OuterRef

from partner_programs.models import PartnerProgram
from users.models import Expert


def program_experts(program_id, *, active_only=True):
    """Expert identities with explicit program membership."""
    organizers = PartnerProgram.managers.through.objects.filter(
        partnerprogram_id=program_id, customuser_id=OuterRef("user_id")
    )
    experts = Expert.objects.filter(programs__pk=program_id).annotate(
        is_organizer=Exists(organizers)
    )
    return experts.filter(user__is_active=True) if active_only else experts


def evaluation_programs(user):
    if not user or not user.is_authenticated or not user.is_active:
        return PartnerProgram.objects.none()
    return PartnerProgram.objects.filter(experts__user_id=user.pk)


def can_evaluate_program(user, program_id):
    return evaluation_programs(user).filter(pk=program_id).exists()
