# Roadmap: DEV-073

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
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
from partner_programs.registration_models import (  # noqa: F401
    PendingProgramRegistration,
    RegistrationConnectionEmail,
    RegistrationConnectionRequest,
    ProgramRegistration,
)
from partner_programs.project_team_policy import team_limit_errors
from partner_programs.solution_models import (  # noqa: F401
    ProgramSolution,
    ProgramSolutionMember,
    SolutionInvitation,
    ProgramSolutionAnswer,
)
from projects.models import Project

User = get_user_model()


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

    PARTICIPATION_FORMAT_INDIVIDUAL_ONLY = "individual_only"
    PARTICIPATION_FORMAT_TEAM_ONLY = "team_only"
    PARTICIPATION_FORMAT_INDIVIDUAL_OR_TEAM = "individual_or_team"

    PARTICIPATION_FORMAT_CHOICES = (
        (PARTICIPATION_FORMAT_INDIVIDUAL_ONLY, "Только индивидуально"),
        (PARTICIPATION_FORMAT_TEAM_ONLY, "Только в команде"),
        (PARTICIPATION_FORMAT_INDIVIDUAL_OR_TEAM, "Индивидуально или в команде"),
    )

    name = models.TextField(
        verbose_name="Название",
    )
    tag = models.TextField(
        verbose_name="Тег",
    )
    PROGRAM_FORMATS = (
        ("accelerator", "Акселератор"),
        ("case_championship", "Кейс-чемпионат"),
        ("hackathon", "Хакатон"),
        ("noncompetitive", "Неконкурсная программа"),
    )
    program_format = models.CharField(
        "Формат программы", max_length=24, choices=PROGRAM_FORMATS, null=True, blank=True
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="created_partner_programs",
    )
    creation_key = models.UUIDField(null=True, blank=True, editable=False)
    creation_fingerprint = models.CharField(
        max_length=64, null=True, blank=True, editable=False
    )
    launch_managed = models.BooleanField(default=False, editable=False)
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
        "Ссылка на мобильную обложку", null=True, blank=True
    )
    image_framing = models.JSONField("Кадрирование изображений", default=dict, blank=True)
    landing_url = models.URLField(
        "Ссылка на сайт программы", null=True, blank=True, max_length=500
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
    evaluation_criteria_locked_at = models.DateTimeField(null=True, editable=False)
    evaluation_criteria_version = models.PositiveIntegerField(default=0, editable=False)
    required_evaluators = models.PositiveIntegerField(
        blank=True,
        null=True,
        editable=False,
        verbose_name="Обязательное число оценщиков на проект",
    )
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
    # До появления выбора формата весь существующий flow остается индивидуальным.
    participation_format = models.CharField(
        max_length=24,
        choices=PARTICIPATION_FORMAT_CHOICES,
        default=PARTICIPATION_FORMAT_INDIVIDUAL_ONLY,
        verbose_name="Разрешенный формат участия",
    )
    # Будущий service считает accepted-участников вместе с капитаном.
    team_min_size = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Минимальный размер команды",
        help_text="Количество принятых участников с учетом капитана",
    )
    team_max_size = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Максимальный размер команды",
        help_text="Количество принятых участников с учетом капитана",
    )
    project_sections = models.JSONField(default=dict, blank=True, verbose_name="Разделы проекта")
    legacy_team_min_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Минимальный размер команды проекта",
        help_text="Количество участников с учётом лидера. Пустое поле снимает ограничение.",
    )
    legacy_team_max_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Максимальный размер команды проекта",
        help_text="Количество участников с учётом лидера. Пустое поле снимает ограничение.",
    )
    datetime_registration_ends = models.DateTimeField(
        verbose_name="Дата окончания регистрации",
        null=True,
        blank=True,
    )
    datetime_application_ends = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата окончания подачи заявок",
        help_text="Отдельный дедлайн Application; другие дедлайны не используются как fallback",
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
        verbose_name="Дата начала",
        null=True,
        blank=True,
    )
    datetime_finished = models.DateTimeField(
        verbose_name="Дата окончания",
        null=True,
        blank=True,
    )
    datetime_created = models.DateTimeField(
        verbose_name="Дата создания", auto_now_add=True
    )
    datetime_updated = models.DateTimeField(
        verbose_name="Дата изменения", auto_now=True
    )

    def is_manager(self, user: User) -> bool:
        """
        Возвращает True, если пользователь — менеджер этой программы.
        """
        if not user or not user.is_authenticated:
            return False
        return self.managers.filter(pk=user.pk).exists()

    def clean(self):
        """Проверяет согласованность формата участия и размеров команды."""
        super().clean()
        self.validate_solution_template_change()
        errors = team_limit_errors(self.legacy_team_min_size, self.legacy_team_max_size)

        if self.participation_format == self.PARTICIPATION_FORMAT_INDIVIDUAL_ONLY:
            if self.team_min_size is not None:
                errors["team_min_size"] = (
                    "Для индивидуального формата минимальный размер команды не задается."
                )
            if self.team_max_size is not None:
                errors["team_max_size"] = (
                    "Для индивидуального формата максимальный размер команды не задается."
                )
        elif self.participation_format in {
            self.PARTICIPATION_FORMAT_TEAM_ONLY,
            self.PARTICIPATION_FORMAT_INDIVIDUAL_OR_TEAM,
        }:
            if self.team_min_size is None:
                errors["team_min_size"] = (
                    "Для командного формата укажите минимальный размер команды."
                )
            elif self.team_min_size < 2:
                errors["team_min_size"] = (
                    "Минимальный размер команды должен быть не меньше двух."
                )

            if self.team_max_size is None:
                errors["team_max_size"] = (
                    "Для командного формата укажите максимальный размер команды."
                )
            elif self.team_max_size < 2:
                errors["team_max_size"] = (
                    "Максимальный размер команды должен быть не меньше двух."
                )
            elif (
                self.team_min_size is not None
                and self.team_max_size < self.team_min_size
            ):
                errors["team_max_size"] = (
                    "Максимальный размер команды не может быть меньше минимального."
                )

        if errors:
            raise ValidationError(errors)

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

    def allows_participation_mode(self, mode: str) -> bool:
        """Возвращает, разрешен ли выбранный финальный формат заявки."""
        allowed_modes = {
            self.PARTICIPATION_FORMAT_INDIVIDUAL_ONLY: {
                Application.PARTICIPATION_MODE_INDIVIDUAL
            },
            self.PARTICIPATION_FORMAT_TEAM_ONLY: {
                Application.PARTICIPATION_MODE_TEAM
            },
            self.PARTICIPATION_FORMAT_INDIVIDUAL_OR_TEAM: {
                Application.PARTICIPATION_MODE_INDIVIDUAL,
                Application.PARTICIPATION_MODE_TEAM,
            },
        }
        return mode in allowed_modes.get(self.participation_format, set())

    def is_application_deadline_passed(self, at=None) -> bool:
        """Проверяет отдельный дедлайн Application без fallback на legacy-поля."""
        if self.datetime_application_ends is None:
            return False
        moment = at if at is not None else timezone.now()
        return moment > self.datetime_application_ends

    class Meta:
        verbose_name = "Программа"
        verbose_name_plural = "Программы"
        # Constraints защищают policy одной программы. Фактический состав Team
        # требует проверки связанных строк в будущем транзакционном service.
        constraints = [
            models.UniqueConstraint(
                fields=("created_by", "creation_key"), name="program_creation_idempotency"
            ),
            models.CheckConstraint(
                check=models.Q(draft=True)
                | models.Q(
                    datetime_started__isnull=False,
                    datetime_finished__isnull=False,
                    datetime_registration_ends__isnull=False,
                ),
                name="published_program_requires_dates",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(team_min_size__isnull=True)
                    | models.Q(team_min_size__gte=2)
                ),
                name="program_team_min_gte_2_or_null",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(team_max_size__isnull=True)
                    | models.Q(team_max_size__gte=2)
                ),
                name="program_team_max_gte_2_or_null",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(team_min_size__isnull=True)
                    | models.Q(team_max_size__isnull=True)
                    | models.Q(team_max_size__gte=models.F("team_min_size"))
                ),
                name="program_team_max_gte_min",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        participation_format="individual_only",
                        team_min_size__isnull=True,
                        team_max_size__isnull=True,
                    )
                    | models.Q(
                        participation_format__in=(
                            "team_only",
                            "individual_or_team",
                        ),
                        team_min_size__isnull=False,
                        team_max_size__isnull=False,
                    )
                ),
                name="program_team_sizes_match_format",
            ),
            models.CheckConstraint(
                check=models.Q(legacy_team_min_size__isnull=True)
                | models.Q(legacy_team_min_size__gte=1),
                name="program_project_team_min_positive",
            ),
            models.CheckConstraint(
                check=models.Q(legacy_team_max_size__isnull=True)
                | models.Q(legacy_team_max_size__gte=1),
                name="program_project_team_max_positive",
            ),
            models.CheckConstraint(
                check=models.Q(legacy_team_min_size__isnull=True)
                | models.Q(legacy_team_max_size__isnull=True)
                | models.Q(legacy_team_max_size__gte=models.F("legacy_team_min_size")),
                name="program_project_team_ordered",
            ),
        ]

    def __str__(self):
        return f"PartnerProgram<{self.pk}> - {self.name}"

    def get_project_submission_deadline(self):
        """Возвращает дедлайн подачи проектов: отдельное поле или дата окончания регистрации."""
        return self.datetime_project_submission_ends or self.datetime_registration_ends

    def is_project_submission_open(self) -> bool:
        deadline = self.get_project_submission_deadline()
        return not (self.launch_managed and self.draft) and (
            deadline is None or deadline >= timezone.now()
        )


class Application(models.Model):
    """Заявка пользователя на участие в партнерской программе."""

    PARTICIPATION_MODE_UNDECIDED = "undecided"
    PARTICIPATION_MODE_INDIVIDUAL = "individual"
    PARTICIPATION_MODE_TEAM = "team"

    PARTICIPATION_MODE_CHOICES = (
        (PARTICIPATION_MODE_UNDECIDED, "Не определен"),
        (PARTICIPATION_MODE_INDIVIDUAL, "Индивидуально"),
        (PARTICIPATION_MODE_TEAM, "В команде"),
    )

    STATUS_DRAFT = "draft"
    STATUS_SUBMITTED = "submitted"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_WITHDRAWN = "withdrawn"
    STATUS_CANCELLED = "cancelled"

    ACTIVE_STATUSES = (
        STATUS_DRAFT,
        STATUS_SUBMITTED,
        STATUS_APPROVED,
    )

    STATUS_CHOICES = (
        (STATUS_DRAFT, "Draft"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_WITHDRAWN, "Withdrawn"),
        (STATUS_CANCELLED, "Cancelled"),
    )

    program = models.ForeignKey(
        PartnerProgram,
        on_delete=models.CASCADE,
        related_name="applications",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="program_applications",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="created_program_applications",
    )
    # Временный default сохраняет совместимость с API и frontend, которые пока
    # не передают формат участия. `undecided` станет default вместе с wizard.
    participation_mode = models.CharField(
        max_length=16,
        choices=PARTICIPATION_MODE_CHOICES,
        default=PARTICIPATION_MODE_INDIVIDUAL,
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
    )
    form_data = models.JSONField(default=dict, blank=True)
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        related_name="applications",
        null=True,
        blank=True,
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()

        errors = {}

        if not self.user_id:
            errors["user"] = (
                "User is required as the application owner and team captain in MVP."
            )

        if self.user_id and self.program_id and self.status in self.ACTIVE_STATUSES:
            duplicate_qs = Application.objects.filter(
                user_id=self.user_id,
                program_id=self.program_id,
                status__in=self.ACTIVE_STATUSES,
            )
            if self.pk:
                duplicate_qs = duplicate_qs.exclude(pk=self.pk)
            if duplicate_qs.exists():
                errors["user"] = (
                    "User already has an active application for this program."
                )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Application"
        verbose_name_plural = "Applications"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "program"],
                condition=models.Q(
                    user__isnull=False,
                    status__in=("draft", "submitted", "approved"),
                ),
                name="uniq_active_application_user_program",
            ),
        ]

    def __str__(self):
        return (
            f"Application<{self.pk}> "
            f"user={self.user_id} program={self.program_id} status={self.status}"
        )


class Team(models.Model):
    """Команда конкретной заявки, независимая от состава связанного Project."""

    application = models.OneToOneField(
        Application,
        on_delete=models.CASCADE,
        related_name="team",
    )
    name = models.CharField(max_length=255, blank=True, default="")
    captain = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="captained_application_teams",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        """Проверяет формат заявки и единого владельца командного MVP."""
        super().clean()

        errors = {}
        if self.application_id:
            application = self.application
            if application.participation_mode != Application.PARTICIPATION_MODE_TEAM:
                errors["application"] = (
                    "Команду можно создать только для заявки с командным форматом."
                )
            if self.captain_id and self.captain_id != application.user_id:
                errors["captain"] = (
                    "Капитан команды должен совпадать с владельцем заявки."
                )

        # Полный invariant намеренно не требует captain TeamMember: при первом
        # сохранении Team связанная запись участника еще не может существовать.
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Команда заявки"
        verbose_name_plural = "Команды заявок"

    def __str__(self):
        return f"Team<{self.pk}> application={self.application_id} name={self.name}"


class TeamMember(models.Model):
    """Членство пользователя в команде конкретной заявки."""

    ROLE_CAPTAIN = "captain"
    ROLE_MEMBER = "member"

    ROLE_CHOICES = (
        (ROLE_CAPTAIN, "Капитан"),
        (ROLE_MEMBER, "Участник"),
    )

    STATUS_INVITED = "invited"
    STATUS_ACCEPTED = "accepted"
    STATUS_DECLINED = "declined"
    STATUS_REMOVED = "removed"
    STATUS_LEFT = "left"

    STATUS_CHOICES = (
        (STATUS_INVITED, "Приглашен"),
        (STATUS_ACCEPTED, "Принят"),
        (STATUS_DECLINED, "Отклонил приглашение"),
        (STATUS_REMOVED, "Исключен"),
        (STATUS_LEFT, "Покинул команду"),
    )

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="members",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="application_team_memberships",
    )
    role = models.CharField(
        max_length=16,
        choices=ROLE_CHOICES,
        default=ROLE_MEMBER,
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_INVITED,
    )
    invited_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="invited_application_team_members",
        null=True,
        blank=True,
    )
    joined_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        """Проверяет роль капитана и фиксирует первое принятие в команду."""
        super().clean()

        errors = {}
        if self.role == self.ROLE_CAPTAIN:
            if self.status != self.STATUS_ACCEPTED:
                errors["status"] = "Капитан должен быть принятым участником команды."
            if self.team_id and self.user_id != self.team.captain_id:
                errors["user"] = "Капитан-участник должен совпадать с капитаном команды."

        if self.status == self.STATUS_ACCEPTED and self.joined_at is None:
            self.joined_at = timezone.now()

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        joined_at_was_missing = self.joined_at is None
        self.full_clean()
        if (
            joined_at_was_missing
            and self.joined_at is not None
            and kwargs.get("update_fields") is not None
        ):
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"joined_at"}
        return super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Участник команды заявки"
        verbose_name_plural = "Участники команд заявок"
        constraints = [
            models.UniqueConstraint(
                fields=["team", "user"],
                name="uniq_team_member_user",
            ),
            models.UniqueConstraint(
                fields=["team"],
                condition=models.Q(
                    role="captain",
                    status="accepted",
                ),
                name="uniq_accepted_captain_team",
            ),
            models.CheckConstraint(
                check=(
                    ~models.Q(role="captain")
                    | models.Q(status="accepted")
                ),
                name="captain_team_member_is_accepted",
            ),
        ]
        # Конфликт участий между командами и индивидуальными заявками проходит
        # через несколько таблиц и требует отдельного транзакционного service.

    def __str__(self):
        return (
            f"TeamMember<{self.pk}> team={self.team_id} "
            f"user={self.user_id} role={self.role} status={self.status}"
        )


class TeamInvite(models.Model):
    """Приглашение зарегистрированного пользователя в команду заявки."""

    STATUS_PENDING = "pending"
    STATUS_ACCEPTED = "accepted"
    STATUS_DECLINED = "declined"
    STATUS_REVOKED = "revoked"

    STATUS_CHOICES = (
        (STATUS_PENDING, "Ожидает ответа"),
        (STATUS_ACCEPTED, "Принято"),
        (STATUS_DECLINED, "Отклонено"),
        (STATUS_REVOKED, "Отозвано"),
    )

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="invites",
        verbose_name="Команда",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="application_team_invites",
        verbose_name="Приглашенный пользователь",
    )
    invited_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="sent_application_team_invites",
        verbose_name="Кем приглашен",
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        verbose_name="Статус",
    )
    resolved_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата ответа",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлено")

    class Meta:
        verbose_name = "Приглашение в команду заявки"
        verbose_name_plural = "Приглашения в команды заявок"
        constraints = [
            # Завершенные приглашения сохраняются в истории и не мешают
            # повторно пригласить пользователя в ту же команду.
            models.UniqueConstraint(
                fields=["team", "user"],
                condition=models.Q(status="pending"),
                name="uniq_pending_invite_team_user",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user", "status", "created_at"],
                name="team_invite_user_status_idx",
            ),
            models.Index(
                fields=["team", "status", "created_at"],
                name="team_invite_team_status_idx",
            ),
        ]

    def __str__(self):
        return (
            f"TeamInvite<{self.pk}> team={self.team_id} "
            f"user={self.user_id} status={self.status}"
        )


class Submission(models.Model):
    """Versioned solution submitted for an application and program stage."""

    STATUS_DRAFT = "draft"
    STATUS_SUBMITTED = "submitted"
    STATUS_RETURNED = "returned"
    STATUS_FINAL = "final"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = (
        (STATUS_DRAFT, "Draft"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_RETURNED, "Returned"),
        (STATUS_FINAL, "Final"),
        (STATUS_CANCELLED, "Cancelled"),
    )

    EDITABLE_STATUSES = (
        STATUS_DRAFT,
        STATUS_RETURNED,
    )

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="submissions",
    )
    program = models.ForeignKey(
        PartnerProgram,
        on_delete=models.CASCADE,
        related_name="submissions",
    )
    submitted_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="program_submissions",
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    form_data = models.JSONField(default=dict, blank=True)
    links = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
    )
    version = models.PositiveIntegerField(default=1)
    stage_key = models.CharField(max_length=128, default="main")
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()

        errors = {}
        if self.application_id:
            application = self.application

            if self.program_id and self.program_id != application.program_id:
                errors["program"] = "Program must match the application's program."

            allowed_submitter_ids = {
                application.user_id,
                application.created_by_id,
            }
            allowed_submitter_ids.discard(None)
            if (
                self.submitted_by_id
                and self.submitted_by_id not in allowed_submitter_ids
                and not (
                    self.submitted_by.is_staff or self.submitted_by.is_superuser
                )
            ):
                errors["submitted_by"] = (
                    "Submitted by must match the application user or creator."
                )

            if self._state.adding and application.status in (
                Application.STATUS_WITHDRAWN,
                Application.STATUS_REJECTED,
                Application.STATUS_CANCELLED,
            ):
                errors["application"] = (
                    "Submissions cannot be created for inactive applications."
                )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def is_draft(self):
        return self.status == self.STATUS_DRAFT

    @property
    def is_submitted(self):
        return self.status == self.STATUS_SUBMITTED

    @property
    def is_final(self):
        return self.status == self.STATUS_FINAL

    @property
    def can_edit(self):
        return self.status in self.EDITABLE_STATUSES

    @property
    def can_submit(self):
        return self.status in self.EDITABLE_STATUSES

    class Meta:
        verbose_name = "Submission"
        verbose_name_plural = "Submissions"
        constraints = [
            models.UniqueConstraint(
                fields=["application", "stage_key", "version"],
                name="uniq_submission_application_stage_version",
            ),
            models.CheckConstraint(
                check=models.Q(version__gte=1),
                name="submission_version_gte_1",
            ),
        ]

    def __str__(self):
        return (
            f"Submission<{self.pk}> application={self.application_id} "
            f"stage={self.stage_key} version={self.version} status={self.status}"
        )


class SubmissionExpertAssignment(models.Model):
    """Назначение эксперта на конкретную зафиксированную сдачу."""

    STATUS_ASSIGNED = "assigned"
    STATUS_COMPLETED = "completed"
    STATUS_REVOKED = "revoked"

    STATUS_CHOICES = (
        (STATUS_ASSIGNED, "Назначено"),
        (STATUS_COMPLETED, "Завершено"),
        (STATUS_REVOKED, "Отозвано"),
    )

    ACTIVE_STATUSES = (
        STATUS_ASSIGNED,
        STATUS_COMPLETED,
    )

    submission = models.ForeignKey(
        Submission,
        on_delete=models.CASCADE,
        related_name="expert_assignments",
    )
    expert = models.ForeignKey(
        "users.Expert",
        on_delete=models.PROTECT,
        related_name="submission_assignments",
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_ASSIGNED,
    )
    assigned_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="assigned_submission_experts",
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    revoked_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="revoked_submission_experts",
        null=True,
        blank=True,
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.TextField(blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Назначение эксперта на Submission"
        verbose_name_plural = "Назначения экспертов на Submission"
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "expert"],
                condition=models.Q(status__in=("assigned", "completed")),
                name="uniq_active_submission_expert_assignment",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status="assigned",
                        completed_at__isnull=True,
                        revoked_at__isnull=True,
                    )
                    | models.Q(
                        status="completed",
                        completed_at__isnull=False,
                        revoked_at__isnull=True,
                    )
                    | models.Q(
                        status="revoked",
                        completed_at__isnull=True,
                        revoked_at__isnull=False,
                    )
                ),
                name="submission_assignment_status_timestamps",
            ),
        ]
        indexes = [
            models.Index(
                fields=["submission", "status"],
                name="subm_assign_status_idx",
            ),
            models.Index(
                fields=["expert", "status"],
                name="expert_assignment_status_idx",
            ),
        ]

    def __str__(self):
        return (
            f"SubmissionExpertAssignment<{self.pk}> "
            f"submission={self.submission_id} expert={self.expert_id} "
            f"status={self.status}"
        )


class Evaluation(models.Model):
    """Единая форма оценки конкретной Submission конкретным экспертом."""

    STATUS_DRAFT = "draft"
    STATUS_SUBMITTED = "submitted"

    STATUS_CHOICES = (
        (STATUS_DRAFT, "Черновик"),
        (STATUS_SUBMITTED, "Отправлено"),
    )

    submission = models.ForeignKey(
        Submission,
        on_delete=models.CASCADE,
        related_name="evaluations",
    )
    expert = models.ForeignKey(
        "users.Expert",
        on_delete=models.PROTECT,
        related_name="submission_evaluations",
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
    )
    comment = models.TextField(blank=True)
    total_score = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        null=True,
        blank=True,
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    amended_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Оценка Submission"
        verbose_name_plural = "Оценки Submission"
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "expert"],
                name="uniq_evaluation_submission_expert",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(status="draft", submitted_at__isnull=True)
                    | models.Q(status="submitted", submitted_at__isnull=False)
                ),
                name="evaluation_status_submitted_at",
            ),
        ]
        indexes = [
            models.Index(
                fields=["submission", "status"],
                name="eval_submission_status_idx",
            ),
            models.Index(
                fields=["expert", "status"],
                name="evaluation_expert_status_idx",
            ),
        ]

    def __str__(self):
        return (
            f"Evaluation<{self.pk}> submission={self.submission_id} "
            f"expert={self.expert_id} status={self.status}"
        )


class EvaluationScore(models.Model):
    """Числовая оценка по одному критерию внутри Evaluation."""

    NUMERIC_CRITERION_TYPES = ("int", "float")

    evaluation = models.ForeignKey(
        Evaluation,
        on_delete=models.CASCADE,
        related_name="scores",
    )
    criterion = models.ForeignKey(
        "project_rates.Criteria",
        on_delete=models.PROTECT,
        related_name="evaluation_scores",
    )
    value = models.DecimalField(max_digits=18, decimal_places=6)
    criterion_name = models.CharField(max_length=50, editable=False)
    criterion_type = models.CharField(max_length=8, editable=False)
    min_value = models.FloatField(null=True, blank=True, editable=False)
    max_value = models.FloatField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def _capture_criterion_snapshot(self):
        if self._state.adding and self.criterion_id:
            self.criterion_name = self.criterion.name
            self.criterion_type = self.criterion.type
            self.min_value = self.criterion.min_value
            self.max_value = self.criterion.max_value

    def _get_criterion_type_for_validation(self):
        if self._state.adding:
            return self.criterion.type if self.criterion_id else None
        return self.criterion_type

    def clean(self):
        super().clean()
        criterion_type = self._get_criterion_type_for_validation()
        errors = {}

        if criterion_type and criterion_type not in self.NUMERIC_CRITERION_TYPES:
            errors["criterion"] = "Для EvaluationScore допустим только числовой критерий."
        if (
            criterion_type == "int"
            and self.value is not None
            and self.value != self.value.to_integral_value()
        ):
            errors["value"] = "Для целочисленного критерия укажите целое значение."

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        from project_rates.criteria_policy import mark_locked
        from project_rates.models import Criteria

        if not self.criterion_id:
            self.full_clean()
        with transaction.atomic():
            program = PartnerProgram.objects.select_for_update().get(
                pk=self.criterion.partner_program_id
            )
            if self._state.adding:
                self.criterion = Criteria.objects.get(
                    pk=self.criterion_id, partner_program=program
                )
            self._capture_criterion_snapshot()
            self.full_clean()
            result = super().save(*args, **kwargs)
            mark_locked(program)
            return result

    class Meta:
        verbose_name = "Оценка по критерию"
        verbose_name_plural = "Оценки по критериям"
        constraints = [
            models.UniqueConstraint(
                fields=["evaluation", "criterion"],
                name="uniq_evaluation_score_criterion",
            ),
        ]
        indexes = [
            models.Index(
                fields=["criterion", "created_at"],
                name="eval_score_criterion_idx",
            ),
        ]

    def __str__(self):
        return (
            f"EvaluationScore<{self.pk}> evaluation={self.evaluation_id} "
            f"criterion={self.criterion_id} value={self.value}"
        )


class EvaluationAmendment(models.Model):
    """Неизменяемый снимок изменения уже отправленной экспертной оценки."""

    evaluation = models.ForeignKey(
        Evaluation,
        on_delete=models.CASCADE,
        related_name="amendments",
    )
    changed_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="evaluation_amendments",
    )
    previous_comment = models.TextField(blank=True)
    comment = models.TextField(blank=True)
    previous_scores = models.JSONField(default=list)
    scores = models.JSONField(default=list)
    previous_total_score = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        null=True,
        blank=True,
    )
    total_score = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Историю изменения оценки нельзя редактировать.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Историю изменения оценки нельзя удалять.")

    class Meta:
        verbose_name = "Изменение экспертной оценки"
        verbose_name_plural = "История изменений экспертных оценок"
        ordering = ("created_at", "id")
        indexes = [
            models.Index(
                fields=["evaluation", "created_at"],
                name="eval_amend_eval_created_idx",
            ),
        ]

    def __str__(self):
        return (
            f"EvaluationAmendment<{self.pk}> evaluation={self.evaluation_id} "
            f"changed_by={self.changed_by_id}"
        )


class ParticipantExportJob(models.Model):
    class Source(models.TextChoices):
        CABINET = "cabinet", "Кабинет организатора"
        ADMIN = "admin", "Админка"

    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        READY = "ready", "Готово"
        FAILED = "failed", "Ошибка"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    program = models.ForeignKey(PartnerProgram, on_delete=models.CASCADE, related_name="+")
    requested_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    source = models.CharField(max_length=8, choices=Source.choices)
    search = models.CharField(max_length=250, blank=True)
    filters = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED)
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
            models.Index(fields=["status", "created_at"], name="participant_export_queue"),
        ]


class PartnerProgramUserProfile(models.Model):
    """
    PartnerProgramUserProfile model

    Attributes:
        user: A ForeignKey of the user.
        partner_program: A ForeignKey of the partner program.
        datetime_created: A DateTimeField indicating date of creation.
        datetime_updated: A DateTimeField indicating date of update.
    """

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

    registration_schema = models.JSONField(default=dict, blank=True, editable=False)
    registration_region = models.CharField(max_length=255, default="", blank=True, editable=False)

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
        help_text="Если указан файл, ссылка берётся из него",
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
        on_delete=models.SET_NULL,
        related_name="program_copies",
        null=True,
        blank=True,
        editable=False,
        verbose_name="Исходный проект",
    )
    is_application_copy = models.BooleanField(
        null=True, blank=True, editable=False, verbose_name="Копия заявки"
    )
    datetime_created = models.DateTimeField(auto_now_add=True)
    datetime_updated = models.DateTimeField(auto_now=True)
    submitted = models.BooleanField(default=False, verbose_name="Проект сдан")
    datetime_submitted = models.DateTimeField(
        null=True, blank=True, verbose_name="Дата сдачи проекта"
    )

    submitted_form = models.JSONField(null=True, blank=True, editable=False)

    def clean(self):
        super().clean()
        if not self.partner_program_id:
            return
        previous = type(self).objects.filter(pk=self.pk).values(
            "partner_program_id", "project_id", "is_application_copy"
        ).first() if self.pk else None
        changed = previous is None or any(
            previous[key] != getattr(self, key) for key in ("partner_program_id", "project_id")
        )
        if changed and previous and previous["is_application_copy"]:
            raise ValidationError(
                {"partner_program": "Копия заявки уже связана с программой."}
            )
        if changed and PartnerProgram.objects.filter(
            pk=self.partner_program_id, solution_storage_mode="solution"
        ).exists():
            raise ValidationError(
                {"partner_program": "В этой программе заявка создаётся как решение."}
            )

    @transaction.atomic
    def save(self, *args, **kwargs):
        # Serialize new legacy links with creation and admission of Solution teams.
        if self.partner_program_id:
            PartnerProgram.objects.select_for_update().filter(pk=self.partner_program_id).first()
            self.clean()
        return super().save(*args, **kwargs)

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
        if isinstance(self.solution_options, list):
            return list(self.solution_options)
        opts = self.options.split("|") if self.options else []
        return [opt.strip() for opt in opts if opt.strip()]

    def clean(self):
        """ModelForm/admin and organizer writes protect the same saved answers."""
        super().clean()
        from partner_programs.services.case_fields import (
            validate_program_case_configuration,
        )
        from partner_programs.services.project_field_definitions import (
            validate_project_field_evolution,
        )

        validate_program_case_configuration(self)
        previous = type(self).objects.filter(pk=self.pk).first() if self.pk else None
        validate_project_field_evolution(previous, self)
        program = PartnerProgram.objects.filter(pk=self.partner_program_id).first()
        has_solution_answers = bool(previous and previous.solution_answers.exists())
        if (
            program and program.solution_storage_mode == "solution"
            or has_solution_answers
        ):
            if has_solution_answers and previous.partner_program_id != self.partner_program_id:
                raise ValidationError(
                    {"partner_program": "Нельзя переносить поле с ответами в другую программу."}
                )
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
        from partner_programs.services.project_field_definitions import (
            validate_project_field_evolution,
        )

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
                validate_project_field_evolution(previous, self)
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
        from partner_programs.services.field_values import validate_field_value_mutation

        validate_field_value_mutation(self)
        from partner_programs.services.case_fields import (
            is_program_case_field,
            validate_case_value,
        )

        if is_program_case_field(self.field):
            if self.field.partner_program_id != self.program_project.partner_program_id:
                raise ValidationError("Поле кейса не относится к программе этой связи.")
            validate_case_value(self.field, self.value_text)

    def save(self, *args, **kwargs):
        # Keep the parent-form instance: its unsaved submitted=True still matters.
        # Admin/model writes obey the same link -> definition lock order as PUT.
        with transaction.atomic():
            PartnerProgramProject.objects.select_for_update().get(pk=self.program_project_id)
            self.field = PartnerProgramField.objects.select_for_update().get(pk=self.field_id)
            self.full_clean()
            return super().save(*args, **kwargs)


from .attention_models import (  # noqa: E402,F401
    ProgramAttentionReminder,
    ProgramAttentionReminderBatch,
)
