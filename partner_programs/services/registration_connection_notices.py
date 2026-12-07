"""Deliver only newly recorded connection notices through the production inbox."""

import logging

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from notifications.models import Notification
from notifications.services import create_notifications
from partner_programs.models import RegistrationConnectionEmail
from partner_programs.services.external_registration import review_programs

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 4


def admin_path(program_id):
    return reverse(
        "admin:partner_programs_partnerprogram_registration_connection",
        args=[program_id],
    )


def reviewers(program_id):
    candidates = (
        ModelBackend()
        .with_perm("partner_programs.change_registrationconnectionrequest")
        .filter(is_staff=True)
    )
    return [
        user
        for user in candidates.order_by("pk")
        if review_programs(user).filter(pk=program_id).exists()
    ]


def record_notices(request):
    recipients = reviewers(request.program_id)
    create_notifications(
        recipient_ids=[user.pk for user in recipients],
        actor_id=None,
        notification_type=Notification.Type.REGISTRATION_CONNECTION_REQUESTED,
        title="Запрос на подключение формы",
        message=f"В программе «{request.program.name}» ожидает обработки запрос.",
        action_url=admin_path(request.program_id),
        event_key=f"registration-connection:{request.pk}",
    )
    configured = settings.PROGRAM_REGISTRATION_REQUEST_EMAILS
    addresses = (
        [(address, None) for address in configured]
        if configured
        else [(user.email, user.pk) for user in recipients]
    )
    unique = {}
    for address, recipient_id in addresses:
        address = (address or "").strip().lower()
        try:
            validate_email(address)
        except ValidationError:
            continue
        unique.setdefault(address, recipient_id)

    RegistrationConnectionEmail.objects.bulk_create(
        [
            RegistrationConnectionEmail(
                request=request,
                address=address,
                recipient_id=recipient_id,
            )
            for address, recipient_id in unique.items()
        ],
    )


def pending_email_ids():
    return list(
        RegistrationConnectionEmail.objects.filter(
            finished_at__isnull=True,
            attempts__lt=MAX_ATTEMPTS,
        )
        .order_by("attempts", "pk")
        .values_list("pk", flat=True)[:100]
    )


@transaction.atomic
def deliver_email(pk):
    row = (
        RegistrationConnectionEmail.objects.select_for_update(of=("self",))
        .select_related("request__program", "recipient")
        .filter(pk=pk)
        .first()
    )
    if not row or row.finished_at or row.attempts >= MAX_ATTEMPTS:
        return
    if row.recipient_id and (
        not review_programs(row.recipient).filter(pk=row.request.program_id).exists()
        or row.address != (row.recipient.email or "").strip().lower()
    ):
        row.finished_at = timezone.now()
        row.save(update_fields=["finished_at"])
        return

    row.attempts += 1
    url = settings.PROGRAM_REGISTRATION_ADMIN_ORIGIN.rstrip("/") + admin_path(
        row.request.program_id,
    )
    try:
        sent = send_mail(
            "Запрос на подключение внешней формы | PROCOLLAB",
            f"Новый запрос для программы «{row.request.program.name}».\n"
            f"Открыть заявку в Django-админке: {url}",
            settings.EMAIL_USER,
            [row.address],
        )
        if not sent:
            raise RuntimeError("Mail backend did not confirm delivery")
    except Exception:
        logger.warning("Unable to deliver registration connection email %s", pk)
        if row.attempts >= MAX_ATTEMPTS:
            row.finished_at = timezone.now()
    else:
        row.sent_at = row.finished_at = timezone.now()
    row.save(update_fields=["attempts", "finished_at", "sent_at"])
