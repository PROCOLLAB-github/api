import logging

from django.db import OperationalError

from procollab.celery import app
from partner_programs.services import publish_finished_program_projects

logger = logging.getLogger(__name__)


@app.task
def publish_finished_program_projects_task() -> int:
    updated_count = publish_finished_program_projects()
    logger.info("Published %s program projects after finish", updated_count)
    return updated_count


@app.task
def send_attention_reminder(pk):
    from partner_programs.services.attention_actions import deliver_reminder

    deliver_reminder(pk)


@app.task
def dispatch_attention_reminders(batch_id=None):
    from partner_programs.services.attention_actions import dispatch_pending_reminders

    return dispatch_pending_reminders(batch_id)


@app.task(
    acks_late=True, reject_on_worker_lost=True, autoretry_for=(OperationalError,),
    retry_backoff=True, soft_time_limit=240, time_limit=270, ignore_result=True,
)
def generate_participant_export(job_id):
    from partner_programs.services.participant_export_jobs import (
        dispatch_next_export,
        process_export_job,
    )

    if process_export_job(job_id):
        dispatch_next_export()


@app.task(ignore_result=True)
def recover_participant_exports():
    from partner_programs.services.participant_export_jobs import (
        delete_expired_exports,
        dispatch_next_export,
    )

    delete_expired_exports()
    dispatch_next_export()


@app.task
def dispatch_program_certificates():
    from partner_programs.services.certificates import dispatch

    return dispatch()


@app.task
def process_program_certificate(certificate_id):
    from partner_programs.services.certificates import process

    return process(certificate_id)


@app.task
def send_test_program_certificate(program_id, user_id, snapshot):
    from django.contrib.auth import get_user_model
    from django.utils import timezone
    from partner_programs.models import PartnerProgram
    from partner_programs.certificate_models import (
        ProgramCertificate,
        ProgramCertificateBatch,
    )
    from partner_programs.services.certificates import (
        render_pdf,
        send_certificate,
        assets_for,
    )
    from partner_programs.services.evaluation_access import person_name

    program = PartnerProgram.objects.get(pk=program_id)
    user = get_user_model().objects.get(pk=user_id)
    batch = ProgramCertificateBatch(program=program, snapshot=snapshot)
    row = ProgramCertificate(
        program=program,
        user=user,
        batch=batch,
        name=person_name(user),
        email=user.email,
        created_at=timezone.now(),
    )
    row.pdf = render_pdf(
        snapshot,
        assets_for(program, snapshot),
        row.name,
        program.name,
        "ПРОБНЫЙ",
        row.created_at,
        program_id=program.pk,
    )
    send_certificate(row, test=True)
