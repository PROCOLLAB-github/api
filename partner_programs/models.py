from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models, transaction
from django.utils import timezone

from files.models import UserFile
from partner_programs.certificate_models import (  # noqa: F401
    ProgramCertificate,
    ProgramCertificateAsset,
    ProgramCertificateBatch,
    ProgramCertificateConfig,
)
from partner_programs.constants import get_default_data_schema
from partner_programs.solution_models import (  # noqa: F401
    ProgramSolution,
    ProgramSolutionMember,
    SolutionInvitation,
    ProgramSolutionAnswer,
)
from projects.models import Project
from partner_programs.attention_models import (  # noqa: F401
    ProgramAttentionReminder,
    ProgramAttentionReminderBatch,
)
from partner_programs.registration_models import (  # noqa: F401
    ProgramRegistration,
    PendingProgramRegistration,
    RegistrationConnectionRequest,
    RegistrationConnectionNotification,
    RegistrationConnectionEmail,
)

User = get_user_model()


class ParticipantExportJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    program = models.ForeignKey(
        "PartnerProgram", on_delete=models.CASCADE, related_name="+"
    )
    requested_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    source = models.CharField(max_length=8)
    parameters = models.JSONField(default=dict)
    status = models.CharField(max_length=8, default="queued")
    detail = models.CharField(max_length=255, blank=True)
    filename = models.TextField(blank=True)
    content = models.BinaryField(null=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    started_at = models.DateTimeField(null=True)
    completed_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["program", "requested_by", "source", "-created_at"],
                name="participant_export_owner",
            ),
            models.Index(
                fields=["status", "created_at"], name="participant_export_queue"
            ),
        ]


class OrganizerGuideSeen(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    guide = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user", "guide"), name="unique_organizer_guide_seen"
            )
        ]


class OrganizerInvitation(models.Model):
    """Program management invitation, independent of expert membership."""

    partner_program = models.ForeignKey(
        "PartnerProgram", on_delete=models.CASCADE, related_name="organizer_invitations"
    )
    email = models.EmailField()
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
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sent_organizer_invitations",
    )
    accepted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="accepted_organizer_invitations",
    )
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["partner_program", "email"],
                condition=models.Q(status="pending"),
                name="unique_pending_org_program_email",
            )
        ]
        indexes = [models.Index(fields=["email", "status"])]


class PartnerProgram(models.Model):
    """
    PartnerProgram model

    Attributes:
        name: A CharField name of the partner program.
        description: A TextField description of the partner program.
        image_address: A URLField image URL address.
        cover_image_address: A URLField cover image URL address.
        advertisement_image_address: A URLField advertisement image URL address.
        presentation_address: A URLField presentation URL address.
        users: A ManyToManyField of users.
        data_schema: A JSONField representing json schema of PartnerProgram fields.

        datetime_started: A DateTimeField indicating date of start.
        datetime_finished: A DateTimeField indicating date of finish.
        datetime_created: A DateTimeField indicating date of creation.
        datetime_updated: A DateTimeField indicating date of update.
    """

    PROJECTS_AVAILABILITY_CHOISES = [
        ("all_users", "Всем пользователям"),
        ("experts_only", "Только экспертам"),
    ]

    name = models.TextField(
        verbose_name="Название",
    )
    tag = models.TextField(
        verbose_name="Тег",
        blank=True,
    )
    description = models.TextField(
        null=True,
        blank=True,
        verbose_name="Описание",
    )
    is_competitive = models.BooleanField(
        default=False,
        verbose_name="Конкурсная программа",
        help_text="Если включено, проекты участников подлежат сдаче на проверку",
    )
    solution_storage_mode = models.CharField(
        max_length=20,
        choices=[("legacy_project", "Проект"), ("solution", "Решение")],
        default="legacy_project",
        verbose_name="Технический режим заявки",
    )
    solution_creation_enabled = models.BooleanField(
        default=False,
        editable=False,
        verbose_name="Создание новых решений включено",
    )
    solution_template = models.CharField(
        max_length=24,
        choices=[("case_championship", "Кейс-чемпионат"), ("hackathon", "Хакатон")],
        null=True,
        blank=True,
        verbose_name="Шаблон формы решения",
    )
    legacy_team_min_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Минимум участников legacy-команды",
        help_text="NULL — без минимума. Проверяется только при сдаче проекта.",
    )
    legacy_team_max_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Максимум участников legacy-команды",
        help_text="NULL — без максимума. Ожидающие приглашения резервируют места.",
    )
    project_sections = models.JSONField(
        default=dict, blank=True, verbose_name="Разделы проекта в программе"
    )
    city = models.TextField(
        verbose_name="Город",
    )
    image_address = models.URLField(
        null=True,
        blank=True,
        verbose_name="Ссылка на аватар",
    )
    cover_image_address = models.URLField(
        null=True,
        blank=True,
        verbose_name="Ссылка на обложку",
    )
    mobile_cover_image_address = models.URLField(
        null=True,
        blank=True,
        verbose_name="Ссылка на мобильную обложку",
    )
    image_framing = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Кадрирование изображений программы",
    )
    advertisement_image_address = models.URLField(
        null=True,
        blank=True,
        verbose_name="Ссылка на обложку для рекламы",
    )
    presentation_address = models.URLField(
        null=True,
        blank=True,
        verbose_name="Ссылка на презентацию",
    )
    registration_link = models.URLField(
        null=True,
        blank=True,
        verbose_name="Ссылка на регистрацию",
        help_text="Адрес страницы регистрации (например, на Tilda)",
    )
    landing_url = models.CharField(
        max_length=200,
        blank=True,
        verbose_name="Ссылка «Подробнее»",
        help_text="Адрес сайта программы с http:// или https://.",
        validators=[
            URLValidator(
                schemes=["http", "https"],
                message="Укажите корректную ссылку с http:// или https://.",
            )
        ],
    )
    max_project_rates = models.PositiveIntegerField(
        null=True,
        blank=True,
        default=1,
        verbose_name="Максимальное количество оценок проектов",
        help_text="Ограничение на число экспертов, которые могут оценить один проект в программе",
    )
    is_distributed_evaluation = models.BooleanField(
        default=False,
        verbose_name="Распределенное оценивание",
        help_text=(
            "Если включено, проекты для оценки доступны только назначенным экспертам"
        ),
    )
    required_evaluators = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Обязательное число оценщиков на проект",
        help_text="Минимум полных оценок. NULL сохраняет прежний режим оценивания.",
    )
    evaluation_criteria_locked_at = models.DateTimeField(null=True, editable=False)
    evaluation_criteria_version = models.PositiveIntegerField(default=0, editable=False)
    data_schema = models.JSONField(
        verbose_name="Схема данных в формате JSON",
        help_text="Ключи - имена полей, значения - тип поля ввода",
        default=get_default_data_schema,
    )
    users = models.ManyToManyField(
        User,
        related_name="partner_programs",
        blank=True,
        verbose_name="Участники программы",
        through="PartnerProgramUserProfile",
    )
    managers = models.ManyToManyField(
        User,
        related_name="managed_partner_programs",
        blank=True,
        verbose_name="Менеджеры программы",
        help_text="Пользователи, имеющие право создавать и редактировать новости",
    )
    draft = models.BooleanField(blank=False, default=True)
    program_format = models.CharField(
        max_length=24,
        choices=[
            ("accelerator", "Акселератор"),
            ("case_championship", "Кейс-чемпионат"),
            ("hackathon", "Хакатон"),
            ("noncompetitive", "Неконкурсная программа"),
        ],
        null=True,
        blank=True,
        verbose_name="Формат программы",
    )
    created_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_partner_programs",
        editable=False,
    )
    creation_key = models.UUIDField(null=True, blank=True, editable=False)
    creation_fingerprint = models.CharField(
        max_length=64, null=True, blank=True, editable=False
    )
    projects_availability = models.CharField(
        choices=PROJECTS_AVAILABILITY_CHOISES,
        max_length=25,
        default="all_users",
        verbose_name="Доступность к дочерним проектам",
    )
    publish_projects_after_finish = models.BooleanField(
        default=False,
        verbose_name="Публиковать проекты после окончания программы",
        help_text="Если включено, проекты участников станут публичными после завершения программы",
    )
    datetime_registration_ends = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата окончания регистрации",
    )
    datetime_project_submission_ends = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата окончания подачи проектов",
        help_text="Если не указано, используется дата окончания регистрации",
    )
    datetime_evaluation_ends = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата окончания оценки проектов",
    )
    datetime_started = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата начала",
    )
    datetime_finished = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата окончания",
    )
    datetime_created = models.DateTimeField(
        verbose_name="Дата создания", auto_now_add=True
    )
    datetime_updated = models.DateTimeField(verbose_name="Дата изменения", auto_now=True)

    def clean(self):
        super().clean()
        self.validate_solution_template_change()
        from partner_programs.project_form import PROJECT_SECTIONS, team_size_errors

        if not isinstance(self.project_sections, dict) or any(
            key not in PROJECT_SECTIONS or not isinstance(value, bool)
            for key, value in self.project_sections.items()
        ):
            raise ValidationError(
                {
                    "project_sections": "Укажите доступные разделы и значения true или false."
                }
            )
        errors = team_size_errors(self.legacy_team_min_size, self.legacy_team_max_size)
        if errors:
            raise ValidationError(
                {f"legacy_{key}": message for key, message in errors.items()}
            )

    def validate_solution_template_change(self, previous=None):
        if not self.pk:
            return
        if previous is None:
            previous = type(self).objects.filter(pk=self.pk).first()
        if previous and previous.solution_template != self.solution_template:
            from partner_programs.solution_forms import has_answers

            if has_answers(self):
                raise ValidationError(
                    {"solution_template": "После появления ответов шаблон нельзя менять."}
                )

    def save(self, *args, **kwargs):
        if self._state.adding and not (self.tag or "").strip():
            self.tag = f"program-{uuid4().hex}"
        fields = kwargs.get("update_fields")
        if self.pk and (fields is None or "solution_template" in fields):
            with transaction.atomic():
                previous = (
                    type(self).objects.select_for_update().filter(pk=self.pk).first()
                )
                self.validate_solution_template_change(previous)
                # Обычный save устаревшей карточки не отменяет операторский откат.
                # Служебный запуск меняется явным update_fields под program lock.
                if previous and (
                    fields is None or "solution_creation_enabled" not in fields
                ):
                    self.solution_creation_enabled = previous.solution_creation_enabled
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    def is_manager(self, user: User) -> bool:
        """
        Возвращает True, если пользователь — менеджер этой программы.
        """
        if not user or not user.is_authenticated:
            return False
        return self.managers.filter(pk=user.pk).exists()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("created_by", "creation_key"),
                name="program_creation_idempotency",
            ),
            models.CheckConstraint(
                check=models.Q(draft=True)
                | (
                    models.Q(datetime_started__isnull=False)
                    & models.Q(datetime_finished__isnull=False)
                    & models.Q(datetime_registration_ends__isnull=False)
                ),
                name="published_program_requires_dates",
            ),
            models.CheckConstraint(
                check=models.Q(legacy_team_min_size__isnull=True)
                | models.Q(legacy_team_min_size__gte=1),
                name="legacy_team_min_positive",
            ),
            models.CheckConstraint(
                check=models.Q(legacy_team_max_size__isnull=True)
                | models.Q(legacy_team_max_size__gte=1),
                name="legacy_team_max_positive",
            ),
            models.CheckConstraint(
                check=models.Q(legacy_team_min_size__isnull=True)
                | models.Q(legacy_team_max_size__isnull=True)
                | models.Q(legacy_team_max_size__gte=models.F("legacy_team_min_size")),
                name="legacy_team_max_gte_min",
            ),
        ]
        verbose_name = "Программа"
        verbose_name_plural = "Программы"

    def __str__(self):
        return f"PartnerProgram<{self.pk}> - {self.name}"

    def get_project_submission_deadline(self):
        """Возвращает дедлайн подачи проектов: отдельное поле или дата окончания регистрации."""
        return self.datetime_project_submission_ends or self.datetime_registration_ends

    def is_project_submission_open(self) -> bool:
        deadline = self.get_project_submission_deadline()
        return deadline is None or deadline >= timezone.now()


class PartnerProgramUserProfile(models.Model):
    """
    PartnerProgramUserProfile model

    Attributes:
        user: A ForeignKey of the user.
        partner_program: A ForeignKey of the partner program.
        datetime_created: A DateTimeField indicating date of creation.
        datetime_updated: A DateTimeField indicating date of update.
    """

    registration_schema = models.JSONField(default=dict, blank=True, editable=False)
    registration_region = models.CharField(
        max_length=255, blank=True, default="", editable=False
    )

    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="partner_program_profiles",
        null=True,
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        related_name="partner_program_profiles",
        null=True,
    )
    partner_program = models.ForeignKey(
        PartnerProgram,
        on_delete=models.CASCADE,
        related_name="partner_program_profiles",
    )
    partner_program_data = models.JSONField()
    welcome_acknowledged_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата подтверждения приветствия программы",
    )
    datetime_created = models.DateTimeField(auto_now_add=True)
    datetime_updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Профиль"
        verbose_name_plural = "Профили"
        unique_together = (
            "user",
            "partner_program",
        )

    def __str__(self):
        return f"PartnerProgramUserProfile<{self.pk}> - {self.user} {self.project} {self.partner_program}"


class PartnerProgramMaterial(models.Model):
    """
    Материал для программы: прямая ссылка или ссылка на прикреплённый файл.
    """

    program = models.ForeignKey(
        PartnerProgram,
        on_delete=models.CASCADE,
        related_name="materials",
        verbose_name="Программа",
    )

    title = models.CharField(
        max_length=255,
        verbose_name="Название материала",
        help_text="Укажите текст для гиперссылки",
    )

    url = models.URLField(
        blank=True,
        null=True,
        verbose_name="Ссылка на материал",
        help_text="Укажите ссылку вручную или прикрепите файл",
    )

    file = models.ForeignKey(
        UserFile,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name="Файл",
        help_text="Если указан файл, ссылка берется из него",
    )

    datetime_created = models.DateTimeField(auto_now_add=True)
    datetime_updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Материал программы"
        verbose_name_plural = "Материалы программ"

    def clean(self):
        if self.file and not self.url:
            self.url = self.file.link

        if not self.file and not self.url:
            raise ValidationError("Необходимо указать либо файл, либо ссылку.")

        if self.file and self.url and self.url != self.file.link:
            raise ValidationError("Укажите либо файл, либо ссылку, но не оба сразу.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} для программы {self.program.name}"


class PartnerProgramProject(models.Model):
    partner_program = models.ForeignKey(
        PartnerProgram, on_delete=models.CASCADE, related_name="program_projects"
    )
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="program_links"
    )
    source_project = models.ForeignKey(
        Project,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="program_copies",
        verbose_name="Исходный проект",
    )
    submitted_form = models.JSONField(null=True, blank=True, editable=False)
    original_case_name = models.TextField(null=True, blank=True, editable=False)
    datetime_created = models.DateTimeField(auto_now_add=True)
    datetime_updated = models.DateTimeField(auto_now=True)
    submitted = models.BooleanField(default=False, verbose_name="Проект сдан")
    datetime_submitted = models.DateTimeField(
        null=True, blank=True, verbose_name="Дата сдачи проекта"
    )

    def clean(self):
        super().clean()
        from projects import team_policy
        from projects.team_errors import TeamError

        if not self.project_id or not self.partner_program_id:
            return
        previous = type(self).objects.filter(pk=self.pk).first() if self.pk else None
        try:
            if previous and (
                previous.project_id != self.project_id
                or previous.partner_program_id != self.partner_program_id
            ):
                raise TeamError(
                    "invalid_program_context",
                    "Связь проекта с программой нельзя переназначить; создайте новую связь.",
                )
            if previous is None:
                if self.partner_program.solution_storage_mode == "solution":
                    raise TeamError(
                        "solution_mode_unavailable",
                        "В этой программе заявка создается как решение.",
                    )
                team_policy.validate_project_binding(self.project, self.partner_program)
            if previous and previous.submitted and not self.submitted:
                raise TeamError(
                    "team_frozen",
                    "Сданный проект нельзя вернуть в draft изменением связи.",
                )
            if self.submitted and (previous is None or not previous.submitted):
                if not self.partner_program.is_competitive:
                    raise TeamError(
                        "invalid_submission", "Программа не является конкурсной."
                    )
                if not self.partner_program.is_project_submission_open():
                    raise TeamError("submission_closed", "Срок подачи проектов завершен.")
                team_policy.validate_submission_team(self.project, self)
                from django.db import connection
                from partner_programs.services.case_fields import (
                    validate_case_before_submission,
                )

                validate_case_before_submission(
                    self, for_update=connection.in_atomic_block
                )
                team_policy.validate_required_program_fields(self)
        except TeamError as error:
            raise ValidationError(
                str(error.detail["detail"]), code=str(error.detail["code"])
            ) from error

    @transaction.atomic
    def save(self, *args, **kwargs):
        from projects.team_policy import lock_team

        context = lock_team(self.project_id, extra_program_ids=[self.partner_program_id])
        self.project = context.project
        self.partner_program = context.programs[self.partner_program_id]
        self.clean()
        previous = next((link for link in context.links if link.pk == self.pk), None)
        self.original_case_name = previous.original_case_name if previous else None
        fields = kwargs.get("update_fields")
        if (
            self.submitted
            and (previous is None or not previous.submitted)
            and (fields is None or "submitted" in fields)
        ):
            from partner_programs.services.project_fields import freeze_project_submission

            freeze_project_submission(self)
            if fields is not None:
                kwargs["update_fields"] = {*fields, "submitted_form", "original_case_name"}
        elif previous and previous.submitted:
            # A stale model save must not overwrite the historical form.
            self.submitted_form = previous.submitted_form
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        from projects.team_policy import lock_team

        context = lock_team(self.project_id)
        current = next((link for link in context.links if link.pk == self.pk), None)
        if current and current.submitted and current.partner_program.is_competitive:
            raise ValidationError(
                "Сданную связь программы нельзя удалить.", code="team_frozen"
            )
        return super().delete(*args, **kwargs)

    def can_edit(self, user: User) -> bool:
        if not user or not user.is_authenticated:
            return False

        if user.is_superuser or user.is_staff:
            return True

        if self.project.leader_id == user.id:
            return not self.submitted

        return False

    class Meta:
        unique_together = ("partner_program", "project")
        verbose_name = "Проект"
        verbose_name_plural = "Проекты"

    def __str__(self):
        return f"{self.project} в программе {self.partner_program}"


class PartnerProgramField(models.Model):
    FIELD_TYPES = [
        ("text", "Однострочный текст"),
        ("textarea", "Многострочный текст"),
        ("checkbox", "Чекбокс"),
        ("select", "Выпадающий список"),
        ("radio", "Радио-кнопка"),
        ("file", "Файл"),
        ("url", "Ссылка"),
        ("number", "Число"),
    ]

    partner_program = models.ForeignKey(
        PartnerProgram, on_delete=models.CASCADE, related_name="fields"
    )
    name = models.CharField(max_length=128, verbose_name="Служебное имя")
    label = models.CharField(max_length=256, verbose_name="Отображаемое название")
    field_type = models.CharField(max_length=20, choices=FIELD_TYPES)
    is_required = models.BooleanField(default=False)
    is_visible = models.BooleanField(default=True, verbose_name="Показывать в форме")
    purpose = models.CharField(max_length=24, default="other")
    position = models.PositiveIntegerField(default=0)
    validation = models.JSONField(default=dict, blank=True)
    help_text = models.TextField(blank=True, null=True)
    show_filter = models.BooleanField(default=False)
    options = models.TextField(
        blank=True, null=True, help_text="Опции через | (для select/radio/checkbox)"
    )
    solution_options = models.JSONField(null=True, blank=True, default=None)

    def __str__(self):
        return f"{self.partner_program.name} — {self.label} ({self.name})"

    class Meta:
        verbose_name = "Дополнительное поле программы"
        verbose_name_plural = "Дополнительные поля программ"
        unique_together = ("partner_program", "name")

    def get_options_list(self) -> list[str]:
        if self.solution_options is not None:
            return list(self.solution_options)
        opts = self.options.split("|") if self.options else []
        return [opt.strip() for opt in opts if opt.strip()]

    def validate_project_answer_changes(self, previous):
        from partner_programs.project_form import validate_project_field_evolution

        if previous is None or (
            previous.partner_program_id == self.partner_program_id
            and previous.field_type == self.field_type
            and previous.options == self.options
            and previous.solution_options == self.solution_options
        ):
            return
        options = (
            self.get_options_list()
            if self.field_type == previous.field_type
            and self.field_type in ("select", "radio")
            and (self.solution_options is None or isinstance(self.solution_options, list))
            else ()
        )
        validate_project_field_evolution(
            previous,
            program_id=self.partner_program_id,
            field_type=self.field_type,
            options=options,
        )

    def clean(self):
        """Apply the same answer protections to both admin editing forms."""
        super().clean()
        from partner_programs.services.case_fields import (
            validate_program_case_configuration,
        )

        validate_program_case_configuration(self)
        previous = type(self).objects.filter(pk=self.pk).first() if self.pk else None
        self.validate_project_answer_changes(previous)
        program = PartnerProgram.objects.filter(pk=self.partner_program_id).first()
        if self.partner_program_id and (
            program
            and program.solution_storage_mode == "solution"
            or previous
            and previous.solution_answers.exists()
        ):
            from partner_programs.solution_form_api import FieldWriteSerializer
            from partner_programs.solution_forms import check_evolution
            from partner_programs.solution_schema import field_data, validate_definition
            from partner_programs.solution_schema import VALIDATION_DEFAULTS
            from partner_programs.solution_errors import SolutionError

            if self.solution_options is not None and not isinstance(
                self.solution_options, list
            ):
                raise ValidationError({"solution_options": "Ожидается список вариантов."})
            if not isinstance(self.validation, dict) or set(self.validation) - set(
                VALIDATION_DEFAULTS
            ):
                raise ValidationError(
                    {"validation": "Ожидается объект поддерживаемых ограничений."}
                )
            candidate = field_data(self)
            serializer = FieldWriteSerializer(data=candidate)
            if not serializer.is_valid():
                raise ValidationError({"validation": str(serializer.errors)})
            try:
                validate_definition(candidate)
                purpose = candidate["purpose"]
                if purpose != "other" and program:
                    others = program.fields.exclude(pk=self.pk)
                    if purpose == "case":
                        from django.db.models import Q

                        duplicate = others.filter(
                            Q(name="case") | Q(purpose=purpose)
                        ).exists()
                    else:
                        duplicate = others.filter(purpose=purpose).exists()
                    if duplicate:
                        raise ValidationError(
                            {"purpose": "Такое назначение уже есть в форме."}
                        )
                if previous:
                    check_evolution(previous, candidate)
            except SolutionError as error:
                raise ValidationError(error.payload["detail"]) from error

    def save(self, *args, **kwargs):
        """Serialize definition edits with program field value writes."""
        from partner_programs.services.case_fields import is_program_case_field

        with transaction.atomic():
            source_id = (
                type(self).objects.filter(pk=self.pk)
                .values_list("partner_program_id", flat=True)
                .first()
                if self.pk
                else None
            )
            programs = {
                program.pk: program
                for program in PartnerProgram.objects.select_for_update()
                .filter(pk__in=(source_id, self.partner_program_id))
                .order_by("pk")
            }
            program = programs.get(self.partner_program_id)
            if program is None:
                raise ValidationError({"partner_program": "Программа не найдена."})
            self.partner_program = program
            previous = (
                type(self).objects.select_for_update().filter(pk=self.pk).first()
                if self.pk
                else None
            )
            if previous and previous.partner_program_id not in programs:
                raise ValidationError(
                    {"partner_program": "Программа поля изменилась. Обновите форму."}
                )
            if (
                self.partner_program.solution_storage_mode == "solution"
                or is_program_case_field(self)
                or (previous and is_program_case_field(previous))
                or previous
                and previous.solution_answers.exists()
            ):
                self.full_clean()
            else:
                self.validate_project_answer_changes(previous)
            return super().save(*args, **kwargs)


class PartnerProgramFieldValue(models.Model):
    program_project = models.ForeignKey(
        PartnerProgramProject, on_delete=models.CASCADE, related_name="field_values"
    )
    field = models.ForeignKey(
        PartnerProgramField, on_delete=models.CASCADE, related_name="values"
    )
    value_text = models.TextField(blank=False)

    class Meta:
        unique_together = ("program_project", "field")
        verbose_name = "Значение поля программы для проекта"
        verbose_name_plural = "Значения полей программы для проекта"
        indexes = [
            models.Index(fields=["program_project"]),
            models.Index(fields=["field"]),
        ]

    def __str__(self):
        return f"{self.field}: {self.value_text[:50]}"

    def get_value(self):
        return self.value_text

    def clean(self):
        from partner_programs.services.field_values import (
            validate_field_value_mutation,
            validate_project_choice_value,
        )

        changed = validate_field_value_mutation(self)
        from partner_programs.services.case_fields import (
            is_program_case_field,
            validate_case_value,
        )

        if is_program_case_field(self.field):
            if self.field.partner_program_id != self.program_project.partner_program_id:
                raise ValidationError("Поле кейса не относится к программе этой связи.")
            validate_case_value(self.field, self.value_text)
        elif changed:
            if self.field.partner_program_id != self.program_project.partner_program_id:
                raise ValidationError(
                    {"field": "Поле не относится к программе этого проекта."}
                )
            if self.field.field_type in ("select", "radio"):
                try:
                    validate_project_choice_value(self.field, self.value_text)
                except ValidationError as error:
                    raise ValidationError({"value_text": error.messages}) from error

    @transaction.atomic
    def save(self, *args, **kwargs):
        # Match PUT's link -> definition order. Keep the parent-form instance for
        # pending submissions, but re-read the definition after acquiring its lock.
        PartnerProgramProject.objects.select_for_update().get(
            pk=self.program_project_id
        )
        self.field = PartnerProgramField.objects.select_for_update().get(
            pk=self.field_id
        )
        self.full_clean()
        return super().save(*args, **kwargs)
