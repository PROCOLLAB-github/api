"""Private, time-limited Excel export jobs for existing program registrations."""

import logging
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import OperationalError, connection, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from core.utils import build_xlsx_download_response
from partner_programs.models import ParticipantExportJob, PartnerProgram
from partner_programs.serializers.participants import ParticipantFilters
from partner_programs.services.participants_excel import (
    export_admin_participant_workbook,
    export_participant_workbook,
)
from partner_programs.services.program_registrations import (
    can_administer_registrations,
    filter_participant_rows,
    registration_programs_for,
    registration_queryset,
    with_participant_region,
)


logger = logging.getLogger(__name__)
JOB_LIFETIME = timedelta(days=1)
WORKER_LOCK_ID = 597_210_049
MAX_SEARCH_LENGTH = ParticipantExportJob._meta.get_field("search").max_length
ADMIN_SOURCE = ParticipantExportJob.Source.ADMIN
CABINET_SOURCE = ParticipantExportJob.Source.CABINET
QUEUED = ParticipantExportJob.Status.QUEUED
READY = ParticipantExportJob.Status.READY
FAILED = ParticipantExportJob.Status.FAILED
EXPIRED = "expired"


class ParticipantExportBusy(Exception):
    message = "Другая выгрузка ещё готовится. Дождитесь её завершения."


def get_export_program(user, program_id, source):
    if source == ADMIN_SOURCE and not can_administer_registrations(user):
        raise PermissionDenied("У вас нет доступа к выгрузке участников этой программы.")
    if not registration_programs_for(user).filter(pk=program_id).exists():
        if not PartnerProgram.objects.filter(pk=program_id).exists():
            raise Http404
        raise PermissionDenied("У вас нет доступа к выгрузке участников этой программы.")
    return get_object_or_404(PartnerProgram.objects.only("name", "data_schema"), pk=program_id)


def participant_export_rows(program_id, search="", *, source=CABINET_SOURCE, filters=None):
    rows = with_participant_region(
        registration_queryset().filter(partner_program_id=program_id)
    ).select_related("partner_program").only(
        "id", "user_id", "partner_program_id", "datetime_created", "partner_program__data_schema",
        "partner_program_data", "registration_schema", "user__first_name", "user__last_name", "user__patronymic",
        "user__email", "user__birthday", "user__city", "user__region", "user__last_activity",
    )
    query = {"search": search, **(filters or {})}
    if source == ADMIN_SOURCE:
        return filter_participant_rows(rows, query, default_order=("pk",))
    return filter_participant_rows(rows, query)


def dispatch_export(job_id):
    from partner_programs.tasks import generate_participant_export

    try:
        generate_participant_export.delay(str(job_id))
    except Exception:
        logger.exception("Could not enqueue participant export %s", job_id)
        ParticipantExportJob.objects.filter(pk=job_id, status=QUEUED).update(
            status=FAILED, detail="Не удалось поставить выгрузку в очередь. Повторите попытку."
        )


def _job_scope(program, user, source):
    return ParticipantExportJob.objects.filter(
        program=program, requested_by=user, source=source
    ).defer("content")


@transaction.atomic
def create_export_job(program, user, *, source, query, selection=None):
    search = query["search"]
    # Only persist filters that affect row selection or order. Pagination never affects Excel.
    filters = ParticipantFilters(instance=query).data
    filters = {key: value for key, value in filters.items() if value}
    for key in ("region_scope", "activity"):
        if filters.get(key) == "all":
            del filters[key]
    if selection:
        # An older worker must fail validation instead of exporting unselected rows.
        filters = {"order": "participant_selection", "query": filters, "selection": selection}
    # Keep creation idempotent for repeated clicks, including in separate tabs.
    PartnerProgram.objects.select_for_update().only("id").get(pk=program.pk)
    now = timezone.now()
    active = _job_scope(program, user, source).filter(status=QUEUED, expires_at__gt=now).first()
    if active:
        if active.search != search or active.filters != filters:
            raise ParticipantExportBusy(ParticipantExportBusy.message)
        return active
    job = ParticipantExportJob.objects.create(
        program=program, requested_by=user, source=source, search=search, filters=filters,
        expires_at=now + JOB_LIFETIME,
    )
    transaction.on_commit(lambda: dispatch_export(job.pk))
    return job


def _effective_status(job):
    if job is not None and job.expires_at <= timezone.now():
        job.status = EXPIRED
        job.detail = "Срок хранения выгрузки истёк. Подготовьте файл заново."
    return job


def latest_export_job(program, user, *, source):
    return _effective_status(_job_scope(program, user, source).order_by("-created_at", "-pk").first())


def get_export_job(program, user, job_id, *, source):
    job = get_object_or_404(_job_scope(program, user, source), pk=job_id)
    return _effective_status(job)


def job_payload(job):
    return {"id": str(job.pk), "status": job.status, "detail": job.detail}


def export_download_response(job):
    ready = ParticipantExportJob.objects.filter(
        pk=job.pk, status=READY, expires_at__gt=timezone.now(), content__isnull=False,
    ).values("content", "filename").first()
    if not ready:
        raise Http404
    response = build_xlsx_download_response(bytes(ready["content"]), base_name=ready["filename"])
    response["Cache-Control"] = "private, no-store"
    return response


def saved_query(job):
    if job.filters.get("order") == "participant_selection":
        return job.filters["query"]
    return job.filters


def _render(job):
    program = get_export_program(job.requested_by, job.program_id, job.source)
    filters = ParticipantFilters(data=saved_query(job))
    filters.is_valid(raise_exception=True)
    rows = participant_export_rows(
        program.pk, job.search, source=job.source, filters=filters.validated_data,
    )
    if job.filters.get("order") == "participant_selection":
        selection = job.filters["selection"]
        if "selected_participant_ids" in selection:
            rows = rows.filter(pk__in=selection["selected_participant_ids"])
        else:
            rows = rows.exclude(pk__in=selection["excluded_participant_ids"])
    if job.source == ADMIN_SOURCE:
        filename = f"{program.name} {timezone.now().strftime('%d-%m-%Y %H:%M:%S')}"
        return export_admin_participant_workbook(program, rows), filename
    return export_participant_workbook(rows), f"program-{program.pk}-participants"


@transaction.atomic
def process_export_job(job_id):
    # One XLSX writer across worker processes. A crashed transaction releases the lock.
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [WORKER_LOCK_ID])
            if not cursor.fetchone()[0]:
                return False
    job = (
        ParticipantExportJob.objects.select_for_update(of=("self",))
        .select_related("requested_by")
        .defer("content")
        .filter(pk=job_id, status=QUEUED, expires_at__gt=timezone.now())
        .first()
    )
    if job is None:
        return True
    job.started_at = timezone.now()
    try:
        job.content, job.filename = _render(job)
    except (PermissionDenied, Http404):
        job.status = FAILED
        job.detail = "Доступ к выгрузке этой программы изменился."
    except OperationalError:
        raise
    except Exception:
        logger.exception("Could not prepare participant export %s", job.pk)
        job.status = FAILED
        job.detail = "Не удалось подготовить Excel. Повторите попытку."
    else:
        job.status = READY
    job.completed_at = timezone.now()
    fields = ["status", "detail", "started_at", "completed_at"]
    if job.status == READY:
        fields.extend(["content", "filename"])
    job.save(update_fields=fields)
    return True


def dispatch_next_export():
    next_id = (
        ParticipantExportJob.objects.filter(status=QUEUED, expires_at__gt=timezone.now())
        .order_by("created_at", "pk").values_list("pk", flat=True).first()
    )
    if next_id:
        dispatch_export(next_id)


def delete_expired_exports():
    ids = list(
        ParticipantExportJob.objects.filter(expires_at__lte=timezone.now())
        .order_by("expires_at", "pk").values_list("pk", flat=True)[:200]
    )
    ParticipantExportJob.objects.filter(pk__in=ids).delete()
