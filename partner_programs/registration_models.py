"""Versioned participant questionnaire, separate from project fields and education."""

import uuid

from django.conf import settings
from django.db import models


class ProgramRegistration(models.Model):
    program = models.OneToOneField(
        "partner_programs.PartnerProgram",
        on_delete=models.CASCADE,
        related_name="registration_config",
        verbose_name="Программа",
    )
    draft = models.JSONField("Черновик анкеты", default=dict)
    published = models.JSONField(
        "Опубликованная анкета", null=True, blank=True, editable=False
    )
    revision = models.PositiveIntegerField("Версия настроек", default=0, editable=False)
    published_version = models.PositiveIntegerField(
        "Версия опубликованной анкеты", default=0, editable=False
    )
    published_at = models.DateTimeField("Дата публикации", null=True, editable=False)

    class Meta:
        verbose_name = "Регистрация программы"
        verbose_name_plural = "Регистрации программ"

    def __str__(self):
        return f"Регистрация программы {self.program_id}"


class PendingProgramRegistration(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    program = models.ForeignKey(
        "partner_programs.PartnerProgram", on_delete=models.CASCADE
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    answers = models.JSONField(default=dict)
    schema = models.JSONField(default=dict)
    generation = models.PositiveIntegerField(default=1)
    confirmed_at = models.DateTimeField(null=True, editable=False)
    last_sent_at = models.DateTimeField(auto_now_add=True)
    delivery_status = models.CharField(max_length=12, default="queued")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["program", "user"], name="unique_pending_program_registration"
            )
        ]
