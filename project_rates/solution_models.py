"""Historical evaluation tables retained for database compatibility."""

from django.conf import settings
from django.db import models

from partner_programs.solution_models import ArchiveRecord


class SolutionScore(ArchiveRecord):
    criteria = models.ForeignKey(
        "project_rates.Criteria", on_delete=models.CASCADE, related_name="solution_scores"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="solution_scores"
    )
    solution = models.ForeignKey(
        "partner_programs.ProgramSolution",
        on_delete=models.CASCADE,
        related_name="scores",
    )
    value = models.CharField(max_length=1000, null=True, blank=True)

    class Meta:
        verbose_name = "Оценка решения"
        verbose_name_plural = "Оценки решений"
        constraints = [
            models.UniqueConstraint(
                fields=["criteria", "user", "solution"],
                name="unique_solution_score_criterion_user",
            )
        ]
        indexes = [
            models.Index(fields=["solution", "user"], name="solution_score_rater_idx")
        ]


class SolutionExpertAssignment(ArchiveRecord):
    partner_program = models.ForeignKey(
        "partner_programs.PartnerProgram",
        on_delete=models.CASCADE,
        related_name="solution_expert_assignments",
    )
    solution = models.ForeignKey(
        "partner_programs.ProgramSolution",
        on_delete=models.CASCADE,
        related_name="expert_assignments",
    )
    expert = models.ForeignKey(
        "users.Expert", on_delete=models.CASCADE, related_name="solution_assignments"
    )
    datetime_created = models.DateTimeField(auto_now_add=True)
    datetime_updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Назначение эксперта на решение"
        verbose_name_plural = "Назначения экспертов на решения"
        constraints = [
            models.UniqueConstraint(
                fields=["partner_program", "solution", "expert"],
                name="unique_solution_expert_assignment",
            )
        ]
        indexes = [
            models.Index(
                fields=["partner_program", "solution"],
                name="solution_assignment_scope_idx",
            ),
            models.Index(
                fields=["partner_program", "expert"],
                name="solution_assignment_expert_idx",
            ),
        ]
