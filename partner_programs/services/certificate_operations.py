"""Operations shared by the certificate API and Django admin."""

import tempfile
import zipfile
from datetime import timedelta

from django.db import transaction
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from partner_programs.certificate_models import (
    ProgramCertificate,
    ProgramCertificateAsset,
    ProgramCertificateBatch,
    ProgramCertificateConfig,
)
from partner_programs.services import certificates as service
from partner_programs.services.certificate_journal import (
    certificate_archive_name,
    selected_rows,
)


TEST_EMAIL_QUEUED = "Пробный сертификат поставлен в очередь. Письмо придет на вашу почту."
PROCESSING_STATUSES = ("pending", "generating", "sending")


def pdf_response(content, filename):
    response = HttpResponse(bytes(content), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def asset_response(program, asset_id):
    asset = get_object_or_404(ProgramCertificateAsset, pk=asset_id, program=program)
    content_type = "font/sfnt" if asset.kind == "font" else "image/png"
    response = HttpResponse(bytes(asset.content), content_type=content_type)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def preview_pdf(program, data):
    config = service.config_for(program)
    service.revision_check(config, data)
    long_name = serializers.BooleanField(default=False).run_validation(
        data.get("long_name", False)
    )
    return service.render_pdf(
        config.draft,
        service.assets_for(program, config.draft),
        "Александра Константиновна Добровольская" if long_name else "Имя участника",
        program.name,
        "ПРОБНЫЙ",
        timezone.localtime(),
        program_id=program.pk,
    )


def request_test_email(program, user, data):
    with transaction.atomic():
        service.config_for(program)
        config = ProgramCertificateConfig.objects.select_for_update().get(program=program)
        service.revision_check(config, data)
        if config.last_test_at and config.last_test_at > timezone.now() - timedelta(
            minutes=1
        ):
            raise ValidationError("Пробное письмо можно отправлять раз в минуту.")
        config.last_test_at = timezone.now()
        config.save(update_fields=["last_test_at"])
    from partner_programs.tasks import send_test_program_certificate

    send_test_program_certificate.delay(program.pk, user.pk, config.draft)


def activate(program, data, public_base_url):
    config = service.config_for(program)
    service.revision_check(config, data)
    draft = service.validate_draft(program, config.draft)
    if (
        ProgramCertificateBatch.objects.filter(program=program, active=True)
        .exclude(snapshot__has_key="manual_action")
        .exists()
    ):
        raise ValidationError("Сначала приостановите текущую выдачу.")
    if ProgramCertificate.objects.filter(
        program=program, status__in=[*PROCESSING_STATUSES, "failed"]
    ).exists():
        raise ValidationError(
            "Сначала завершите предыдущую выдачу: возобновите очередь и повторите ошибки."
        )
    issue_at = timezone.now()
    if program.datetime_finished is None:
        raise ValidationError("Укажите окончание программы перед запуском выдачи.")
    if draft["timing"] == "scheduled":
        issue_at = parse_datetime(draft["scheduled_at"] or "")
        if (
            not issue_at
            or issue_at <= timezone.now()
            or issue_at < program.datetime_finished
        ):
            raise ValidationError("Укажите будущую дату не ранее окончания программы.")
    if not service.recipient_users(program, draft["audience"]).exists():
        raise ValidationError("Нет участников, подходящих под выбранное условие.")
    assets = service.assets_for(program, draft)
    # Later program renaming must not alter PDFs in an existing batch.
    draft["program_name"] = program.name
    ProgramCertificateBatch.objects.create(
        program=program,
        snapshot=draft,
        background=assets["background"],
        signature=assets["signature"],
        issue_at=issue_at,
        public_base_url=public_base_url,
    )


def set_queue_state(program, action):
    if action not in ("pause", "resume"):
        raise ValidationError("Неизвестное действие с очередью.")
    batch = (
        ProgramCertificateBatch.objects.select_for_update()
        .filter(program=program)
        .exclude(snapshot__has_key="manual_action")
        .order_by("-pk")
        .first()
    )
    if not batch:
        raise ValidationError("Выдача еще не запущена.")
    batch.active = action == "resume"
    batch.save(update_fields=["active"])


def retry_failed(program, data):
    rows = ProgramCertificate.objects.filter(program=program, status="failed")
    ids = data.get("ids")
    if ids is not None:
        serializer = serializers.ListField(
            child=serializers.UUIDField(), min_length=1, max_length=100
        )
        rows = rows.filter(pk__in=serializer.run_validation(ids))
    # Retry requires an active batch. Pause remains authoritative for every worker.
    if rows.filter(batch__active=False).exists():
        raise ValidationError("Возобновите выдачу перед повторной отправкой.")
    return rows.update(status="pending", error="", queued_at=None, claimed_at=None)


def current_certificate_pdf(program, config, row, public_base_url):
    if row.status in PROCESSING_STATUSES:
        raise ValidationError("Сертификат еще готовится. Дождитесь завершения обработки.")
    if not row.pdf or service.outdated_certificate(row, config.draft):
        draft = service.validate_draft(program, config.draft)
        content = service.render_pdf(
            draft,
            service.assets_for(program, draft),
            row.name,
            program.name,
            str(row.pk).upper(),
            timezone.localtime(row.created_at),
            program_id=program.pk,
        )
        row.batch = service.manual_batch(program, draft, public_base_url, "refresh")
        row.rendered_batch = row.batch
        row.pdf = content
        row.status = "sent" if row.sent_at or row.status == "sent" else "ready"
        row.error = ""
        row.save(
            update_fields=["batch", "rendered_batch", "pdf", "status", "error", "sent_at"]
        )
    return bytes(row.pdf)


def updated_pdf(program, certificate_id, data, public_base_url):
    config = service.config_for(program)
    service.revision_check(config, data)
    row = get_object_or_404(
        ProgramCertificate.objects.select_for_update(of=("self",)).select_related(
            "batch", "rendered_batch", "program"
        ),
        program=program,
        pk=certificate_id,
    )
    content = current_certificate_pdf(program, config, row, public_base_url)
    return pdf_response(content, "certificate-" + str(row.pk)[:8])


def published_pdf(program, certificate_id):
    row = get_object_or_404(
        ProgramCertificate, program=program, pk=certificate_id, pdf__isnull=False
    )
    return pdf_response(row.pdf, "certificate-" + str(row.pk)[:8])


def selected_archive(program, data, public_base_url):
    config = service.config_for(program)
    rows = (
        selected_rows(program, data)
        .select_for_update(of=("self",))
        .select_related("batch", "rendered_batch", "program")
        .defer(None)
    )
    published_only = serializers.BooleanField(default=False).run_validation(
        data.get("published_only", False)
    )
    if not published_only:
        service.revision_check(config, data)
    if published_only and rows.filter(pdf__isnull=True).exists():
        raise ValidationError("Сначала подготовьте PDF для всех выбранных участников.")
    if rows.filter(status__in=PROCESSING_STATUSES).exists():
        raise ValidationError("Дождитесь завершения обработки выбранных сертификатов.")
    output = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            names = set()
            for row in rows.iterator(chunk_size=20):
                content = (
                    bytes(row.pdf)
                    if published_only
                    else current_certificate_pdf(program, config, row, public_base_url)
                )
                archive.writestr(certificate_archive_name(row.name, names), content)
        output.seek(0)
    except Exception:
        output.close()
        raise
    response = FileResponse(output, as_attachment=True, filename="certificates.zip")
    response["Cache-Control"] = "private, no-store"
    return response
