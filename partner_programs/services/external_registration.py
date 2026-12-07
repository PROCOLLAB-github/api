from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from partner_programs.models import PartnerProgram, RegistrationConnectionRequest
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.services.program_launch import managed_program
from project_rates.workspace import WorkspaceConflict


Request = RegistrationConnectionRequest
APPROVAL_PERMISSION = "partner_programs.change_registrationconnectionrequest"


def can_approve(user):
    return user.is_active and user.is_staff and user.has_perm(APPROVAL_PERMISSION)


def review_programs(user):
    programs = PartnerProgram.objects.all()
    if not can_approve(user) or not user.has_perm("partner_programs.change_partnerprogram"):
        return programs.none()
    if not user.is_superuser and user.groups.filter(name=SCOPED_ADMIN_GROUP).exists():
        return programs.filter(managers=user)
    return programs


def connection_data(program):
    request = program.registration_connection_requests.exclude(
        status=Request.Status.SUPERSEDED
    ).first()
    if request is None:
        return None
    return {
        "id": request.pk,
        "status": request.status,
        "website_url": request.website_url,
        "comment": request.comment,
        "contact": request.contact,
        "created_at": request.created_at,
        "reviewed_at": request.reviewed_at,
    }


def validate_url(value):
    try:
        URLValidator(schemes=("http", "https"))(value)
    except DjangoValidationError as exc:
        raise ValidationError(
            {"url": "Укажите действующую ссылку http или https."}
        ) from exc


@transaction.atomic
def request_connection(pk, user, *, url, comment="", contact=""):
    program = managed_program(pk, user, lock=True)
    validate_url(url)
    previous_url = program.registration_link or ""
    previous = program.registration_connection_requests.filter(
        status=Request.Status.REQUESTED
    ).first()
    request_data = {
        "website_url": url,
        "comment": comment,
        "contact": contact,
        "previous_url": previous_url,
    }
    if previous and all(
        getattr(previous, key) == value for key, value in request_data.items()
    ):
        return program
    if previous:
        previous.status = Request.Status.SUPERSEDED
        previous.save(update_fields=["status"])
    request = Request.objects.create(program=program, requested_by=user, **request_data)
    from partner_programs.services.registration_connection_notices import record_notices

    record_notices(request)
    return program


@transaction.atomic
def approve_connection(pk, user, *, request_id, url):
    if not can_approve(user):
        raise PermissionDenied("У вас нет права подключать внешние формы.")
    program = managed_program(pk, user, lock=True)
    validate_url(url)
    request = program.registration_connection_requests.filter(pk=request_id).first()
    if (
        request
        and request.status == Request.Status.CONNECTED
        and request.approved_url == url
    ):
        if program.registration_link == url:
            return program
    if (
        request is None
        or request.status != Request.Status.REQUESTED
        or request.previous_url != (program.registration_link or "")
    ):
        raise WorkspaceConflict(
            "stale_registration_connection",
            "Запрос или ссылка регистрации изменились. Обновите страницу. При необходимости отправьте новый запрос.",
        )
    program.registration_link = url
    program.save(update_fields=["registration_link", "datetime_updated"])
    request.status = Request.Status.CONNECTED
    request.approved_url = url
    request.reviewed_by = user
    request.reviewed_at = timezone.now()
    request.save(update_fields=["status", "approved_url", "reviewed_by", "reviewed_at"])
    return program
