"""Schema mappings retained until the archived data is separately reconciled."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class ArchiveQuerySet(models.QuerySet):
    def _readonly(self, *args, **kwargs):
        raise ValidationError("Записи архива нельзя изменять.")

    delete = bulk_create = bulk_update = _readonly

    def update(self, **kwargs):
        # Django's deletion collector schedules SET_NULL even for unrelated users.
        # Never execute an UPDATE against archive records.
        if kwargs == {"archived_by": None} and not self.exists():
            return 0
        self._readonly()


class ArchiveRecord(models.Model):
    objects = ArchiveQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        raise ValidationError("Записи архива нельзя изменять.")


class ActiveSolutionManager(models.Manager.from_queryset(ArchiveQuerySet)):
    def get_queryset(self):
        return super().get_queryset().filter(archived_at__isnull=True)


class ProgramSolution(ArchiveRecord):
    program = models.ForeignKey(
        "partner_programs.PartnerProgram",
        on_delete=models.CASCADE,
        related_name="solutions",
    )
    captain = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    name = models.CharField(max_length=256, default="Новое решение")
    version = models.PositiveBigIntegerField(default=1)
    status = models.CharField(
        max_length=12,
        default="draft",
        choices=[("draft", "Черновик"), ("submitted", "Сдано")],
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    submission_snapshot = models.JSONField(null=True, blank=True)
    published_at = models.DateTimeField(
        null=True, blank=True, editable=False, verbose_name="Дата публикации"
    )
    archived_at = models.DateTimeField(null=True, editable=False)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="archived_program_solutions",
        editable=False,
    )
    archive_reason = models.CharField(
        max_length=32,
        null=True,
        editable=False,
        choices=[
            ("detached", "Снятие заявки"),
            ("registration_removed", "Удаление регистрации"),
        ],
    )
    archive_snapshot = models.JSONField(null=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    objects = ActiveSolutionManager()
    all_objects = ArchiveQuerySet.as_manager()

    class Meta:
        base_manager_name = "all_objects"
        default_manager_name = "objects"
        verbose_name = "Решение программы"
        verbose_name_plural = "Решения программ"
        ordering = ["created_at", "pk"]
        indexes = [
            models.Index(
                fields=["program", "published_at", "id"],
                condition=models.Q(published_at__isnull=False),
                name="solution_publication_idx",
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["program", "captain"],
                condition=models.Q(archived_at__isnull=True),
                name="unique_active_solution_captain",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        archived_at__isnull=True,
                        archive_reason__isnull=True,
                        archive_snapshot__isnull=True,
                    )
                    | models.Q(
                        archived_at__isnull=False,
                        archive_reason__isnull=False,
                        archive_reason__in=["detached", "registration_removed"],
                        archive_snapshot__isnull=False,
                    )
                ),
                name="solution_archive_consistent",
            ),
            models.CheckConstraint(
                check=models.Q(version__gte=1), name="solution_version_positive"
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status="draft",
                        submitted_at__isnull=True,
                        submission_snapshot__isnull=True,
                    )
                    | models.Q(
                        status="submitted",
                        submitted_at__isnull=False,
                        submission_snapshot__isnull=False,
                    )
                ),
                name="solution_submission_consistent",
            ),
        ]


class SolutionRegistrationRemoval(ArchiveRecord):
    """Audit exists even when removed registrations had no solution."""

    program = models.ForeignKey(
        "partner_programs.PartnerProgram",
        on_delete=models.PROTECT,
        related_name="solution_registration_removals",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    actor_name = models.CharField(max_length=512)
    registrations = models.JSONField()
    deleted_count = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "Удаление регистраций решений"
        verbose_name_plural = "Аудит удаления регистраций решений"
        constraints = [
            models.CheckConstraint(
                check=models.Q(deleted_count__gte=1),
                name="solution_registration_removal_positive",
            )
        ]


class SolutionAdministrativeChange(ArchiveRecord):
    """Privileged changes retain the original submission and every later revision."""

    solution = models.ForeignKey(
        ProgramSolution, on_delete=models.PROTECT, related_name="administrative_changes"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    actor_name = models.CharField(max_length=512)
    action = models.CharField(
        max_length=32,
        choices=[
            ("change_case", "Смена кейса"),
            ("remove_member", "Исключение участника"),
            ("archive", "Снятие заявки"),
            ("remove_registrations", "Удаление регистраций"),
        ],
    )
    before_version = models.PositiveBigIntegerField()
    after_version = models.PositiveBigIntegerField()
    case_field_id = models.PositiveBigIntegerField(null=True)
    previous_case = models.TextField(null=True)
    case_name = models.CharField(max_length=1000, null=True)
    removed_member = models.JSONField(null=True)
    removed_members = models.JSONField(null=True)
    registration_removal = models.ForeignKey(
        SolutionRegistrationRemoval,
        null=True,
        on_delete=models.PROTECT,
        related_name="changes",
    )
    revoked_invitation_ids = models.JSONField(default=list)
    archived_at = models.DateTimeField(null=True)
    archive_reason = models.CharField(max_length=32, null=True)
    archive_snapshot = models.JSONField(null=True)
    removed_assignment_ids = models.JSONField(default=list)
    score_count = models.PositiveIntegerField(default=0)
    was_submitted = models.BooleanField()
    before_snapshot = models.JSONField(null=True)
    after_snapshot = models.JSONField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Административное изменение решения"
        verbose_name_plural = "История административных изменений решений"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                check=(
                    models.Q(
                        action="change_case",
                        case_field_id__isnull=False,
                        case_name__isnull=False,
                        removed_member__isnull=True,
                        removed_members__isnull=True,
                        registration_removal__isnull=True,
                        archived_at__isnull=True,
                        archive_reason__isnull=True,
                        archive_snapshot__isnull=True,
                    )
                    | models.Q(
                        action="remove_member",
                        case_field_id__isnull=True,
                        previous_case__isnull=True,
                        case_name__isnull=True,
                        removed_member__isnull=False,
                        removed_members__isnull=True,
                        registration_removal__isnull=True,
                        archived_at__isnull=True,
                        archive_reason__isnull=True,
                        archive_snapshot__isnull=True,
                    )
                    | models.Q(
                        action="archive",
                        removed_members__isnull=True,
                        case_field_id__isnull=True,
                        previous_case__isnull=True,
                        case_name__isnull=True,
                        removed_member__isnull=True,
                        archived_at__isnull=False,
                        archive_reason__in=["detached", "registration_removed"],
                        archive_reason__isnull=False,
                        archive_snapshot__isnull=False,
                    )
                    | models.Q(
                        action="remove_registrations",
                        case_field_id__isnull=True,
                        previous_case__isnull=True,
                        case_name__isnull=True,
                        removed_member__isnull=True,
                        removed_members__isnull=False,
                        registration_removal__isnull=False,
                        archived_at__isnull=True,
                        archive_reason__isnull=True,
                        archive_snapshot__isnull=True,
                    )
                ),
                name="solution_admin_action_consistent",
            ),
            models.UniqueConstraint(
                fields=["solution", "after_version"],
                name="unique_solution_admin_revision",
            ),
            models.CheckConstraint(
                check=models.Q(before_version__gte=1)
                & models.Q(after_version=models.F("before_version") + 1),
                name="solution_admin_version_step",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        was_submitted=True,
                        before_snapshot__isnull=False,
                        after_snapshot__isnull=False,
                    )
                    | models.Q(
                        was_submitted=False,
                        before_snapshot__isnull=True,
                        after_snapshot__isnull=True,
                    )
                ),
                name="solution_admin_snapshots_consistent",
            ),
        ]


class ProgramSolutionMember(ArchiveRecord):
    solution = models.ForeignKey(
        ProgramSolution, on_delete=models.CASCADE, related_name="members"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=128, null=True, blank=True)
    specialization = models.CharField(max_length=100, null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["joined_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["solution", "user"], name="unique_solution_member"
            )
        ]


class SolutionInvitation(ArchiveRecord):
    solution = models.ForeignKey(
        ProgramSolution, on_delete=models.CASCADE, related_name="invitations"
    )
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=128, null=True, blank=True)
    specialization = models.CharField(max_length=100, null=True, blank=True)
    motivational_letter = models.TextField(null=True, blank=True)
    status = models.CharField(
        max_length=12,
        default="pending",
        choices=[
            ("pending", "Ожидает ответа"),
            ("accepted", "Принято"),
            ("declined", "Отклонено"),
        ],
    )
    version = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["solution", "recipient"],
                condition=models.Q(status="pending"),
                name="unique_pending_solution_invite",
            ),
            models.CheckConstraint(
                check=models.Q(version__gte=1), name="solution_invite_version_positive"
            ),
            models.CheckConstraint(
                check=models.Q(status__in=["pending", "accepted", "declined"]),
                name="solution_invite_status_valid",
            ),
        ]


class ProgramSolutionAnswer(ArchiveRecord):
    solution = models.ForeignKey(
        ProgramSolution, on_delete=models.CASCADE, related_name="answers"
    )
    field = models.ForeignKey(
        "partner_programs.PartnerProgramField",
        on_delete=models.PROTECT,
        related_name="solution_answers",
    )
    value = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["solution", "field"], name="unique_solution_answer"
            )
        ]
