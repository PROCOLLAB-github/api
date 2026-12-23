from django.db.models.deletion import ProtectedError
from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver

from partner_programs.models import PartnerProgram
from project_rates.models import Criteria, SolutionExpertAssignment, SolutionScore


@receiver(post_save, sender=PartnerProgram)
def create_comment(sender, instance, created, **kwargs):
    if instance.solution_storage_mode != "legacy_project":
        return
    Criteria.objects.get_or_create(
        name="Комментарий",
        description="Доп. поле для впечатлений о проекте",
        type="str",
        partner_program_id=instance.id,
    )


@receiver(pre_delete, sender=SolutionScore)
@receiver(pre_delete, sender=SolutionExpertAssignment)
def preserve_solution_evaluation(sender, instance, **kwargs):
    # Keep historical rows even when a related program, expert or criterion is deleted.
    raise ProtectedError("Сохранённые данные оценки решений защищены.", [instance])
