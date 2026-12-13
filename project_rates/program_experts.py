from django.db.models import Exists, OuterRef, Q

from partner_programs.models import PartnerProgram
from partner_programs.permissions import active_programs
from users.models import Expert


SOLUTION_ORGANIZER_EVALUATION = Q(
    draft=False, solution_storage_mode="solution", is_competitive=True,
)


def program_experts(program_id, *, active_only=True):
    """Expert identities eligible for assignment, including Solution organizers."""
    organizers = PartnerProgram.managers.through.objects.filter(
        partnerprogram_id=program_id, customuser_id=OuterRef("user_id")
    )
    independent = Expert.programs.through.objects.filter(
        partnerprogram_id=program_id, expert_id=OuterRef("pk")
    )
    solution_program = active_programs(
        PartnerProgram.objects.filter(SOLUTION_ORGANIZER_EVALUATION, pk=program_id)
    )
    experts = Expert.objects.annotate(is_organizer=Exists(organizers)).filter(
        Q(Exists(independent)) | (Q(is_organizer=True) & Exists(solution_program))
    )
    return experts.filter(user__is_active=True) if active_only else experts


def evaluation_programs(user):
    if not user or not user.is_authenticated or not user.is_active:
        return PartnerProgram.objects.none()
    independent = Expert.programs.through.objects.filter(
        partnerprogram_id=OuterRef("pk"), expert__user_id=user.pk
    )
    manages = PartnerProgram.managers.through.objects.filter(
        partnerprogram_id=OuterRef("pk"), customuser_id=user.pk
    )
    return active_programs(PartnerProgram.objects.filter(
        Q(Exists(independent)) | (Q(Exists(manages)) & SOLUTION_ORGANIZER_EVALUATION)
    ))


def can_evaluate_program(user, program_id):
    return evaluation_programs(user).filter(pk=program_id).exists()
