import re
from urllib.parse import urlencode

from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.http import Http404
from django.template.loader import render_to_string
from django_rest_passwordreset.signals import reset_password_token_created
from rest_framework.exceptions import APIException

from users.models import CustomUser, Expert, Investor, Member, Mentor


@receiver(post_save, sender=CustomUser)
def create_or_update_user_types(sender, instance, created, **kwargs):
    if created:
        if instance.user_type == CustomUser.MEMBER:
            Member.objects.create(user=instance)
        elif instance.user_type == CustomUser.MENTOR:
            Mentor.objects.create(user=instance)
        elif instance.user_type == CustomUser.EXPERT:
            Expert.objects.create(user=instance)
        elif instance.user_type == CustomUser.INVESTOR:
            Investor.objects.create(user=instance)
    # check that the change wasn't about ordering scores
    current_ordering_score = instance.calculate_ordering_score()
    if instance.ordering_score != current_ordering_score:
        instance.ordering_score = current_ordering_score
        instance.save()


@receiver(post_save, sender=CustomUser)
def update_dataset_migration_applied(sender, instance, **kwargs):
    """Update the `dataset_migration_applied` attribute based on the presence of `v2_speciality` and `skills`."""

    def update_migration():
        dataset_migration_applied = bool(
            instance.v2_speciality and instance.skills.exists()
        )
        if instance.dataset_migration_applied != dataset_migration_applied:
            CustomUser.objects.filter(pk=instance.pk).update(
                dataset_migration_applied=dataset_migration_applied
            )

    # Delayed execution until transaction completes.
    transaction.on_commit(update_migration)


@receiver(reset_password_token_created)
def password_reset_token_created(sender, instance, reset_password_token, *args, **kwargs):
    reset_password_url = (
        f"https://app.procollab.ru/auth/reset_password/?token={reset_password_token.key}"
    )
    request_data = getattr(getattr(instance, "request", None), "data", {})
    registration_program_id = request_data.get("registration_program_id")
    if isinstance(registration_program_id, (int, str)) and re.fullmatch(
        r"[1-9][0-9]{0,9}", str(registration_program_id)
    ):
        from partner_programs.models import PartnerProgram
        from partner_programs.services.native_registration import frontend_url

        # A published form still serves existing participants after registration closes.
        if PartnerProgram.objects.filter(
            pk=int(registration_program_id),
            draft=False,
            registration_config__published__mode="native",
        ).exists():
            query = urlencode(
                {
                    "token": reset_password_token.key,
                    "registration_program": registration_program_id,
                }
            )
            reset_password_url = f"{frontend_url()}/program-password-reset/?{query}"
    organizer_token = request_data.get("organizer_invitation_token")
    if organizer_token:
        from partner_programs.services.organizers import (
            organizer_frontend_url,
            token_invitation,
        )

        try:
            invitation = token_invitation(organizer_token, allow_accepted=True)
        except (APIException, Http404):
            invitation = None
        if (
            invitation
            and invitation.email.lower() == reset_password_token.user.email.lower()
        ):
            query = urlencode(
                {
                    "token": reset_password_token.key,
                    "organizer_invitation": organizer_token,
                }
            )
            reset_password_url = (
                f"{organizer_frontend_url()}/organizer-password-reset/?{query}"
            )
    context = {
        "user": reset_password_token.user,
        "email": reset_password_token.user.email,
        "reset_password_url": reset_password_url,
    }

    email_html_message = render_to_string("email/password_reset_email.html", context)
    email_plaintext_message = render_to_string("email/password_reset_email.txt", context)

    msg = EmailMultiAlternatives(
        "Сброс пароля | Procollab",
        email_plaintext_message,
        settings.EMAIL_USER,
        [reset_password_token.user.email],
    )
    msg.attach_alternative(email_html_message, "text/html")
    msg.send()
