"""Protect archived database references during the code-only retirement."""

from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.db.models.signals import pre_delete
from django.dispatch import receiver

from files.models import UserFile
from partner_programs.solution_models import (
    ProgramSolution,
    ProgramSolutionAnswer,
    ProgramSolutionMember,
    SolutionAdministrativeChange,
    SolutionInvitation,
    SolutionRegistrationRemoval,
)


@receiver(pre_delete, sender=ProgramSolution)
@receiver(pre_delete, sender=ProgramSolutionMember)
@receiver(pre_delete, sender=ProgramSolutionAnswer)
@receiver(pre_delete, sender=SolutionInvitation)
@receiver(pre_delete, sender=SolutionAdministrativeChange)
@receiver(pre_delete, sender=SolutionRegistrationRemoval)
def protect_archived_record(sender, instance, **kwargs):
    raise ProtectedError("Нельзя удалить связанную архивную запись.", [instance])


def used_by_archived_record(link):
    # Protect even unpublished drafts and their file references.
    if ProgramSolutionAnswer.objects.filter(value__url=link).exists():
        return True
    snapshots = ProgramSolution.all_objects.filter(
        Q(submission_snapshot__isnull=False) | Q(archive_snapshot__isnull=False)
    ).values_list("submission_snapshot", "archive_snapshot")
    for pair in snapshots.iterator():
        for snapshot in pair:
            if not isinstance(snapshot, dict):
                continue
            for answer in snapshot.get("answers") or ():
                value = answer.get("value") if isinstance(answer, dict) else None
                if isinstance(value, dict) and value.get("url") == link:
                    return True
    return False


@receiver(pre_delete, sender=UserFile, dispatch_uid="protect_solution_snapshot_file")
def protect_snapshot_file(sender, instance, using, **kwargs):
    sender.objects.using(using).select_for_update().filter(pk=instance.pk).first()
    if used_by_archived_record(instance.pk):
        raise ProtectedError("Файл используется в архивной записи.", [instance])
