"""Store anonymous usage separately from short-lived, manager-only results."""

import uuid

from django.conf import settings
from django.db import models


class ReportAttempt(models.Model):
    """One idempotent API request. No chat text or identity in the usage log."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scenario = models.UUIDField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    source = models.CharField(max_length=8)
    kind = models.CharField(max_length=16, default="started")
    metric = models.CharField(max_length=16, blank=True)
    retry = models.BooleanField(default=False)
    refresh = models.BooleanField(default=False)
    elapsed_ms = models.PositiveIntegerField(default=0)
    scenario_ms = models.PositiveBigIntegerField(default=0)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cost_microrub = models.PositiveBigIntegerField(default=0)
    cost_uncertain = models.BooleanField(default=False)


class ReportResult(models.Model):
    """Temporary read-only snapshot. Expiration also applies to idempotent replays."""

    attempt = models.OneToOneField(ReportAttempt, on_delete=models.CASCADE, primary_key=True)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    program = models.ForeignKey("partner_programs.PartnerProgram", on_delete=models.CASCADE)
    expires_at = models.DateTimeField(db_index=True)
    response = models.JSONField()


class MonthlySpend(models.Model):
    """A single conditional UPDATE reserves the upper bound before each paid call."""

    month = models.DateField(primary_key=True)
    spent_microrub = models.PositiveBigIntegerField(default=0)
    reserved_microrub = models.PositiveBigIntegerField(default=0)
    warned = models.BooleanField(default=False)
