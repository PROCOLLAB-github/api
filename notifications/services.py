import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from django.db import transaction

from notifications.models import Notification


def _validate_action_url(action_url: str | None, notification_type: str) -> str | None:
    """Разрешает только внутренние маршруты office, сформированные backend-кодом."""
    if action_url is None:
        return None
    if notification_type == Notification.Type.REGISTRATION_CONNECTION_REQUESTED:
        if not re.fullmatch(
            r"/admin/partner_programs/partnerprogram/[1-9][0-9]*/registration/connection/",
            action_url,
        ):
            raise ValueError("Ожидается путь к запросу на подключение формы.")
        return action_url
    parsed = urlsplit(action_url)
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.fragment
        or not parsed.path.startswith("/office/")
        or parsed.path.startswith("//")
        or "\\" in action_url
    ):
        raise ValueError("action_url должен быть относительным маршрутом /office/.")
    return action_url


def _notification_defaults(
    *,
    actor_id: int | None,
    notification_type: str,
    title: str,
    message: str,
    action_url: str | None,
    image_url: str | None = None,
) -> dict:
    try:
        category = Notification.TYPE_CATEGORY[notification_type]
    except KeyError as exc:
        raise ValueError("Неизвестный тип уведомления.") from exc
    return {
        "actor_id": actor_id,
        "type": notification_type,
        "category": category,
        "title": title,
        "message": message,
        "image_url": image_url,
        "action_url": _validate_action_url(action_url, notification_type),
    }


@transaction.atomic
def create_notification(
    *,
    recipient_id: int,
    actor_id: int | None,
    notification_type: str,
    title: str,
    message: str,
    action_url: str | None,
    event_key: str,
    image_url: str | None = None,
) -> Notification | None:
    """Создаёт идемпотентное уведомление внутри транзакции события.

    image_url задаёт визуальный источник отдельно от actor. Повтор события
    не переписывает сохранённые текст и изображение старого уведомления.
    """
    if actor_id is not None and actor_id == recipient_id:
        return None
    notification, _created = Notification.objects.get_or_create(
        recipient_id=recipient_id,
        event_key=event_key,
        defaults=_notification_defaults(
            actor_id=actor_id,
            notification_type=notification_type,
            title=title,
            message=message,
            action_url=action_url,
            image_url=image_url,
        ),
    )
    return notification


@transaction.atomic
def create_notifications(
    *,
    recipient_ids: Iterable[int | None],
    actor_id: int | None,
    notification_type: str,
    title: str,
    message: str,
    action_url: str | None,
    event_key: str,
    image_url: str | None = None,
) -> list[Notification]:
    """Создаёт уведомления уникальным получателям одним INSERT.

    image_url общий для события и не влияет на исключение автора из получателей.
    Конфликт event_key сохраняет исходное уведомление, включая его изображение.
    """
    recipients = sorted(
        {
            recipient_id
            for recipient_id in recipient_ids
            if recipient_id is not None and recipient_id != actor_id
        }
    )
    if not recipients:
        return []
    defaults = _notification_defaults(
        actor_id=actor_id,
        notification_type=notification_type,
        title=title,
        message=message,
        action_url=action_url,
        image_url=image_url,
    )
    notifications = [
        Notification(
            recipient_id=recipient_id,
            event_key=event_key,
            **defaults,
        )
        for recipient_id in recipients
    ]
    # UniqueConstraint остаётся окончательной защитой от retry и гонок.
    return Notification.objects.bulk_create(notifications, ignore_conflicts=True)
