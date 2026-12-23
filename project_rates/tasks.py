from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone

from procollab.celery import app


@app.task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def send_expert_invitation(invitation_id, token):
    from partner_programs.models import PartnerProgram
    from partner_programs.permissions import active_programs
    from project_rates.models import ExpertInvitation
    from project_rates.workspace import digest

    rows = ExpertInvitation.objects.filter(
        pk=invitation_id,
        token_digest=digest(token),
        status="pending",
        expires_at__gt=timezone.now(),
        partner_program_id__in=active_programs(PartnerProgram.objects.all()).values("pk"),
    )
    invitation = rows.select_related("partner_program").first()
    if not invitation:
        return
    context = {
        "program_name": invitation.partner_program.name,
        "email": invitation.email,
        "invitation_url": getattr(
            settings, "EXPERT_WORKSPACE_FRONTEND_URL", "https://app.procollab.ru"
        ).rstrip("/")
        + "/expert-invitation/"
        + token,
        "expires_at": invitation.expires_at,
        "logo_url": "https://786505.selcdn.ru/app_files/procollab_logo.png",
    }
    try:
        message = EmailMultiAlternatives(
            "Приглашение эксперта | PROCOLLAB",
            render_to_string("email/expert_invitation.txt", context),
            settings.EMAIL_USER,
            [invitation.email],
        )
        message.attach_alternative(
            render_to_string("email/expert_invitation.html", context), "text/html"
        )
        if not message.send():
            raise RuntimeError("Invitation delivery did not complete")
        rows.update(delivery_status="sent")
    except Exception:
        rows.update(delivery_status="failed")
        raise
