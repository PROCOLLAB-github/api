from django.db.models.signals import m2m_changed
from django.dispatch import receiver

from partner_programs.models import PartnerProgram
from users.models import Expert


@receiver(m2m_changed, sender=PartnerProgram.managers.through)
def ensure_solution_organizer_expert_identity(sender, instance, action, reverse, pk_set, using, **kwargs):
    if action != "post_add" or not pk_set:
        return
    if reverse:
        solution = PartnerProgram.objects.using(using).filter(
            pk__in=pk_set, solution_storage_mode="solution",
        ).exists()
        user_ids = {instance.pk} if solution else ()
    else:
        user_ids = pk_set if instance.solution_storage_mode == "solution" else ()
    if user_ids:
        Expert.objects.using(using).bulk_create(
            [Expert(user_id=user_id) for user_id in sorted(user_ids)],
            ignore_conflicts=True,
        )
