from django.conf import settings
from django.db.models import CharField, Q, Value
from django.db.models.functions import Cast, Concat

from notifications.models import Notification


ANGULAR_NOTIFICATION_TYPES = (
    Notification.Type.REGISTRATION_CONNECTION_REQUESTED,
    Notification.Type.PROGRAM_ATTENTION_REMINDER,
    Notification.Type.PROJECT_INVITE_CREATED,
    Notification.Type.PROJECT_INVITE_ACCEPTED,
    Notification.Type.PROJECT_INVITE_DECLINED,
    Notification.Type.PROJECT_INVITE_REVOKED,
    Notification.Type.VACANCY_RESPONSE_CREATED,
    Notification.Type.VACANCY_RESPONSE_ACCEPTED,
    Notification.Type.VACANCY_RESPONSE_DECLINED,
    Notification.Type.PROGRAM_NEWS_PUBLISHED,
    Notification.Type.PROGRAM_MATERIAL_PUBLISHED,
    Notification.Type.COURSE_ACCESS_OPENED,
)


def get_visible_notifications(user):
    """Returns the notification surface available to the current frontend."""
    from partner_programs.services.external_registration import review_programs

    admin_paths = review_programs(user).annotate(
        notice_path=Concat(
            Value("/admin/partner_programs/partnerprogram/"),
            Cast("pk", CharField()),
            Value("/registration/connection/"),
        ),
    ).values("notice_path")
    queryset = Notification.objects.filter(recipient=user).filter(
        ~Q(type=Notification.Type.REGISTRATION_CONNECTION_REQUESTED)
        | Q(action_url__in=admin_paths)
    )
    if settings.NEXTGEN_SURFACE_ENABLED:
        return queryset
    return queryset.filter(type__in=ANGULAR_NOTIFICATION_TYPES)
