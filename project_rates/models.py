from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import models, transaction
from .constants import VERBOSE_TYPES

from partner_programs.models import PartnerProgram, PartnerProgramProject
from projects.models import Project
from .validators import ProjectScoreValidator

User = get_user_model()


def preserved_criteria_programs(programs):
    scored_programs = SolutionScore.objects.using(programs.db).values(
        "criteria__partner_program_id"
    )
    return programs.filter(
        models.Q(solution_storage_mode="solution") | models.Q(pk__in=scored_programs)
    )


class CriteriaQuerySet(models.QuerySet):
    @transaction.atomic
    def delete(self):
        from .criteria_policy import locked

        programs = (
            preserved_criteria_programs(PartnerProgram._base_manager.using(self.db))
            .select_for_update()
            .filter(pk__in=self.values("partner_program_id"))
            .order_by("pk")
        )
        if any(locked(program) for program in programs):
            raise ValidationError("После первой оценки критерии нельзя удалять.")
        return super().delete()


class Criteria(models.Model):
    """
    Criteria model

    Attributes:
        name:  A CharField name of the criteria
        description: A TextField description of criteria
        type: A CharField choice between "str", "int", "bool" and "float"
        min_value: Optional FloatField for numeric values
        max_value: Optional FloatField for numeric values
        partner_program: A ForeignKey connection to PartnerProgram model

    """

    name = models.CharField(verbose_name="Название", max_length=50)
    description = models.TextField(verbose_name="Описание", null=True, blank=True)
    type = models.CharField(verbose_name="Тип", max_length=8, choices=VERBOSE_TYPES)

    min_value = models.FloatField(
        verbose_name="Минимально допустимое числовое значение",
        help_text="(если есть)",
        null=True,
        blank=True,
    )
    max_value = models.FloatField(
        verbose_name="Максимально допустимое числовое значение",
        help_text="(если есть)",
        null=True,
        blank=True,
    )
    partner_program = models.ForeignKey(
        PartnerProgram,
        on_delete=models.CASCADE,
        related_name="criterias",
    )

    objects = CriteriaQuerySet.as_manager()

    @transaction.atomic
    def save(self, *args, **kwargs):
        from .criteria_policy import locked

        previous = type(self).objects.filter(pk=self.pk).first() if self.pk else None
        program_ids = {self.partner_program_id}
        if previous:
            program_ids.add(previous.partner_program_id)

        definition = ("name", "description", "type", "min_value", "max_value", "partner_program_id")
        changed = previous is None or any(
            getattr(previous, field) != getattr(self, field) for field in definition
        )
        # Preserve definitions used by historical solution scores.
        programs = (
            preserved_criteria_programs(PartnerProgram._base_manager.all())
            .select_for_update()
            .filter(pk__in=program_ids)
            .order_by("pk")
        )
        if changed and any(locked(program) for program in programs):
            raise ValidationError("После первой оценки критерии нельзя менять.")
        return super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        if self.pk is None:
            return super().delete(using=using, keep_parents=keep_parents)
        from .criteria_policy import locked

        with transaction.atomic(using=using):
            program = (
                preserved_criteria_programs(PartnerProgram._base_manager.using(using))
                .select_for_update()
                .filter(pk=self.partner_program_id)
                .first()
            )
            if program and locked(program):
                raise ValidationError("После первой оценки критерии нельзя удалять.")
            return super().delete(using=using, keep_parents=keep_parents)

    def __str__(self):
        return f"Criteria<{self.id}> - {self.name} {self.partner_program.name}"

    class Meta:
        verbose_name = "Критерий оценки проекта"
        verbose_name_plural = "Критерии оценки проектов"


class ProjectScore(models.Model):
    """
    ProjectScore model

    Attributes:
        criteria:  A ForeignKey connection to Criteria model
        user:  A ForeignKey connection to User model

        value: CharField for value


    """

    criteria = models.ForeignKey(
        Criteria, on_delete=models.CASCADE, related_name="scores"
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="scores")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="scores")

    value = models.CharField(
        verbose_name="Значение", max_length=1000, null=True, blank=True
    )

    def __str__(self):
        return f"ProjectScore<{self.id}> - {self.criteria.name}"

    def save(self, *args, **kwargs):
        from .criteria_policy import mark_locked

        with transaction.atomic():
            program = PartnerProgram.objects.select_for_update().get(
                pk=self.criteria.partner_program_id
            )
            criterion = Criteria.objects.get(pk=self.criteria_id, partner_program=program)
            ProjectScoreValidator.validate(
                criteria_type=criterion.type,
                value=self.value,
                criteria_min_value=criterion.min_value,
                criteria_max_value=criterion.max_value,
            )
            super().save(*args, **kwargs)
            mark_locked(program)

    class Meta:
        verbose_name = "Оценка проекта"
        verbose_name_plural = "Оценки проектов"
        unique_together = ("criteria", "user", "project")


class ProjectExpertAssignment(models.Model):
    partner_program = models.ForeignKey(
        PartnerProgram,
        on_delete=models.CASCADE,
        related_name="project_expert_assignments",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="expert_assignments",
    )
    expert = models.ForeignKey(
        "users.Expert",
        on_delete=models.CASCADE,
        related_name="project_assignments",
    )
    datetime_created = models.DateTimeField(auto_now_add=True)
    datetime_updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Назначение проекта эксперту"
        verbose_name_plural = "Назначения проектов экспертам"
        unique_together = ("partner_program", "project", "expert")
        indexes = [
            models.Index(fields=["partner_program", "project"]),
            models.Index(fields=["partner_program", "expert"]),
        ]

    def __str__(self):
        return (
            f"Assignment<{self.id}> program={self.partner_program_id} "
            f"project={self.project_id} expert={self.expert_id}"
        )

    def has_scores(self) -> bool:
        return ProjectScore.objects.filter(
            project_id=self.project_id,
            user_id=self.expert.user_id,
            criteria__partner_program_id=self.partner_program_id,
        ).exists()

    def clean(self):
        errors = {}

        if self.pk:
            previous = (
                type(self).objects.select_related("expert").filter(pk=self.pk).first()
            )
            identity = (self.partner_program_id, self.project_id, self.expert_id)
            if previous and identity != (
                previous.partner_program_id,
                previous.project_id,
                previous.expert_id,
            ):
                if previous.has_scores():
                    raise ValidationError(
                        "Нельзя изменить назначение с сохранённой оценкой."
                    )

        if (
            self.expert_id
            and self.partner_program_id
            and not self.expert.programs.filter(id=self.partner_program_id).exists()
        ):
            errors["expert"] = "Эксперт не состоит в указанной программе."

        if (
            self.project_id
            and self.partner_program_id
            and not PartnerProgramProject.objects.filter(
                partner_program_id=self.partner_program_id,
                project_id=self.project_id,
            ).exists()
        ):
            errors["project"] = "Проект не привязан к указанной программе."

        if self.partner_program_id and self.project_id:
            max_rates = self.partner_program.max_project_rates
            if max_rates:
                assignments_qs = ProjectExpertAssignment.objects.filter(
                    partner_program_id=self.partner_program_id,
                    project_id=self.project_id,
                )
                if self.pk:
                    assignments_qs = assignments_qs.exclude(pk=self.pk)
                if assignments_qs.count() >= max_rates:
                    errors["partner_program"] = (
                        "Достигнуто максимальное количество назначенных экспертов "
                        "для этого проекта в программе."
                    )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.has_scores():
            raise ValidationError(
                "Нельзя удалить назначение: эксперт уже оценил этот проект."
            )
        return super().delete(*args, **kwargs)


class ExpertCaseScope(models.Model):
    """Program-specific eligibility; no row means all current and future cases."""

    partner_program = models.ForeignKey(
        PartnerProgram, on_delete=models.CASCADE, related_name="expert_case_scopes"
    )
    expert = models.ForeignKey(
        "users.Expert", on_delete=models.CASCADE, related_name="case_scopes"
    )
    all_cases = models.BooleanField(default=True)
    case_names = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["partner_program", "expert"],
                name="unique_program_expert_case_scope",
            )
        ]


class ExpertInvitation(models.Model):
    """Email invitation; only a digest of the bearer credential is stored."""

    partner_program = models.ForeignKey(
        PartnerProgram, on_delete=models.CASCADE, related_name="expert_invitations"
    )
    email = models.EmailField()
    all_cases = models.BooleanField(default=True)
    case_names = models.JSONField(default=list, blank=True)
    token_digest = models.CharField(max_length=64, unique=True)
    status = models.CharField(
        max_length=12,
        default="pending",
        choices=[(v, v) for v in ("pending", "accepted", "revoked")],
    )
    delivery_status = models.CharField(
        max_length=12,
        default="queued",
        choices=[(v, v) for v in ("queued", "sent", "failed")],
    )
    invited_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name="sent_expert_invitations"
    )
    accepted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="accepted_expert_invitations",
    )
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["partner_program", "email"],
                condition=models.Q(status="pending"),
                name="unique_pending_expert_program_email",
            )
        ]
        indexes = [models.Index(fields=["email", "status"])]


from .solution_models import SolutionScore, SolutionExpertAssignment  # noqa: E402,F401
