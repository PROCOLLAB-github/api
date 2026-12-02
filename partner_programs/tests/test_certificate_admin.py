import io
import zipfile
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from partner_programs.certificate_models import (
    ProgramCertificate,
    ProgramCertificateAsset,
    ProgramCertificateBatch,
    ProgramCertificateConfig,
)
from partner_programs.services import certificates
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_user,
)


class ProgramCertificateAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.program = create_partner_program()
        cls.other_program = create_partner_program()
        cls.manager = create_user(is_staff=True, is_active=True)
        cls.program.managers.add(cls.manager)
        cls.scoped_group, _ = Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)
        cls.manager.groups.add(cls.scoped_group)
        cls.change_permission = Permission.objects.get(
            content_type__app_label="partner_programs", codename="change_partnerprogram"
        )
        cls.manager.user_permissions.add(cls.change_permission)
        cls.member = create_program_member(cls.program).user

    def setUp(self):
        self.client.force_login(self.manager)
        self.config = certificates.config_for(self.program)

    def path(self, action, program=None, *args):
        return reverse(
            "admin:partner_programs_partnerprogram_certificate_" + action,
            args=[(program or self.program).pk, *args],
        )

    def save_payload(self, **overrides):
        response = self.client.get(self.path("settings"))
        self.assertEqual(response.status_code, 200)
        fields = response.context["form"]
        return {
            **{
                field.name: field.value() if field.value() is not None else ""
                for field in fields
            },
            **overrides,
        }

    def make_row(self, *, program=None, user=None, status="ready", pdf=b"%PDF-saved"):
        program = program or self.program
        batch = ProgramCertificateBatch.objects.create(
            program=program,
            snapshot=certificates.default_draft(),
            issue_at=timezone.now(),
            public_base_url="https://example.com",
        )
        user = user or self.member
        return ProgramCertificate.objects.create(
            program=program,
            batch=batch,
            rendered_batch=batch if pdf else None,
            user=user,
            name="Анна Крылова",
            email=user.email,
            status=status,
            pdf=pdf,
        )

    def test_settings_get_does_not_create_draft(self):
        self.other_program.managers.add(self.manager)
        response = self.client.get(self.path("settings", self.other_program))
        self.assertContains(response, "СЕРТИФИКАТ")
        self.assertFalse(
            ProgramCertificateConfig.objects.filter(program=self.other_program).exists()
        )

    def test_links_permissions_and_csrf(self):
        program_url = reverse(
            "admin:partner_programs_partnerprogram_change", args=[self.program.pk]
        )
        self.assertContains(self.client.get(program_url), self.path("settings"))
        self.assertContains(
            self.client.get(self.path("settings")), 'name="rotation_signature"'
        )
        self.assertEqual(self.client.get(self.path("action")).status_code, 405)
        self.assertEqual(self.client.get(self.path("journal_retry")).status_code, 405)

        outsider = create_user(is_staff=True, is_active=True)
        outsider.user_permissions.add(self.change_permission)
        outsider.groups.add(self.scoped_group)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.path("settings")).status_code, 404)
        self.assertEqual(self.client.get(self.path("journal_zip")).status_code, 404)
        self.assertEqual(
            self.client.post(self.path("action"), {"action": "pause"}).status_code, 404
        )

        self.manager.user_permissions.remove(self.change_permission)
        self.client.force_login(self.manager)
        self.assertContains(
            self.client.get(self.path("settings")),
            "У вас нет доступа к управлению сертификатами программы.",
            status_code=403,
        )
        self.manager.user_permissions.add(self.change_permission)

        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.manager)
        self.assertEqual(
            csrf.post(self.path("action"), {"action": "pause"}).status_code, 403
        )
        self.assertEqual(
            csrf.post(self.path("journal_selection"), {"action": "send"}).status_code, 403
        )

    def test_upload_and_draft_share_assets_revision_and_validation(self):
        image = io.BytesIO()
        Image.new("RGB", (20, 20)).save(image, format="PNG")
        upload = SimpleUploadedFile("фон.png", image.getvalue(), "image/png")
        response = self.client.post(
            self.path("action"),
            {"action": "upload", "kind": "background", "file": upload},
        )
        self.assertRedirects(response, self.path("settings"))
        asset = ProgramCertificateAsset.objects.get(
            program=self.program, kind="background"
        )
        self.assertEqual(
            self.client.get(self.path("asset", self.program, asset.pk)).status_code, 200
        )
        foreign = ProgramCertificateAsset.objects.create(
            program=self.other_program,
            kind="background",
            name="Чужой",
            content=b"png",
            width=20,
            height=20,
        )
        self.assertEqual(
            self.client.get(self.path("asset", self.program, foreign.pk)).status_code, 404
        )

        font_path = (
            Path(settings.BASE_DIR) / "assets" / "users" / "user_CV" / "Mont-Regular.ttf"
        )
        font_upload = SimpleUploadedFile(font_path.name, font_path.read_bytes())
        self.assertRedirects(
            self.client.post(
                self.path("action"),
                {"action": "upload", "kind": "font", "file": font_upload},
            ),
            self.path("settings"),
        )
        font = ProgramCertificateAsset.objects.get(program=self.program, kind="font")

        data = self.save_payload(
            font_family_name=f"custom-{font.pk}",
            orientation="portrait",
            title="Диплом",
            rotation_signature=-47,
            visible_title="on",
            background_id=asset.pk,
        )
        self.assertRedirects(
            self.client.post(self.path("settings"), data), self.path("settings")
        )
        self.config.refresh_from_db()
        self.assertEqual(self.config.revision, 2)
        self.assertEqual(self.config.draft["orientation"], "portrait")
        self.assertEqual(self.config.draft["title"], "Диплом")
        self.assertEqual(self.config.draft["layout"]["signature"]["rotation"], -47)
        self.assertEqual(self.config.draft["background_id"], asset.pk)
        self.assertEqual(
            self.config.draft["layout"]["name"]["font_family"], f"custom-{font.pk}"
        )
        self.assertNotIn("title", self.config.draft["hidden_elements"])

        response = self.client.post(
            self.path("settings"), {**data, "title": "Устаревший шаблон"}
        )
        self.assertContains(response, "Настройки изменены другим организатором.")
        response = self.client.post(
            self.path("settings"), {**data, "revision": 2, "background_id": foreign.pk}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"]["background_id"].errors)
        response = self.client.post(
            self.path("settings"), {**data, "revision": 2, "rotation_title": 181}
        )
        self.assertContains(
            response, "Угол поворота должен быть от −180 до 180 градусов."
        )
        self.config.refresh_from_db()
        self.assertEqual(self.config.revision, 2)

    @patch("partner_programs.tasks.send_test_program_certificate.delay")
    @patch(
        "partner_programs.services.certificates.render_pdf", return_value=b"%PDF-example"
    )
    def test_preview_test_email_scheduling_and_queue(self, render_pdf, test_delay):
        path = self.path("action")
        result = self.client.post(
            path, {"action": "preview", "revision": 1, "long_name": "true"}
        )
        self.assertEqual(result.content, b"%PDF-example")
        self.assertIn("no-store", result["Cache-Control"])
        self.assertEqual(
            render_pdf.call_args.args[2], "Александра Константиновна Добровольская"
        )
        self.assertFalse(ProgramCertificate.objects.exists())

        self.assertRedirects(
            self.client.post(
                path, {"action": "test", "revision": 1, "email": self.member.email}
            ),
            self.path("settings"),
        )
        test_delay.assert_called_once_with(
            self.program.pk, self.manager.pk, self.config.draft
        )
        result = self.client.post(path, {"action": "test", "revision": 1}, follow=True)
        self.assertContains(result, "Пробное письмо можно отправлять раз в минуту.")

        scheduled = timezone.localtime(
            self.program.datetime_finished + timezone.timedelta(days=1)
        ).replace(microsecond=0)
        data = self.save_payload(
            audience="all",
            timing="scheduled",
            scheduled_at=scheduled.strftime("%Y-%m-%dT%H:%M:%S"),
        )
        self.assertRedirects(
            self.client.post(self.path("settings"), data), self.path("settings")
        )
        result = self.client.post(
            path, {"action": "activate", "revision": 2}, follow=True
        )
        self.assertContains(result, "Подтвердите запуск выдачи.")
        self.assertFalse(ProgramCertificateBatch.objects.exists())
        self.assertRedirects(
            self.client.post(
                path, {"action": "activate", "revision": 2, "confirm": "yes"}
            ),
            self.path("settings"),
        )
        batch = ProgramCertificateBatch.objects.get()
        self.assertEqual(batch.issue_at, scheduled)
        self.assertTrue(batch.active)
        self.client.post(path, {"action": "pause"})
        batch.refresh_from_db()
        self.assertFalse(batch.active)
        self.client.post(path, {"action": "resume"})
        batch.refresh_from_db()
        self.assertTrue(batch.active)

    @patch(
        "partner_programs.services.certificates.render_pdf", return_value=b"%PDF-current"
    )
    def test_journal_published_and_updated_downloads_and_selection(self, render_pdf):
        ready = self.make_row()
        failed = self.make_row(user=create_user(), status="failed", pdf=None)
        foreign = self.make_row(program=self.other_program, user=create_user())
        result = self.client.get(self.path("journal"), {"status": "pdf_failed"})
        self.assertContains(result, "Ошибка PDF")
        self.assertContains(result, "Повторить ошибки по фильтру")
        self.assertEqual(result.context["page"]["count"], 1)
        self.assertEqual(
            self.client.get(self.path("pdf", self.program, foreign.pk)).status_code, 404
        )
        self.assertEqual(
            self.client.get(self.path("pdf", self.program, ready.pk)).content,
            b"%PDF-saved",
        )

        response = self.client.get(self.path("journal_zip"))
        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as archive:
            self.assertEqual(archive.read("Анна Крылова.pdf"), b"%PDF-saved")

        selection_url = self.path("journal_selection")
        payload = {
            "action": "archive",
            "revision": 1,
            "confirm": "yes",
            "ids": [failed.pk],
        }
        response = self.client.post(selection_url, payload)
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as archive:
            self.assertEqual(archive.read("Анна Крылова.pdf"), b"%PDF-current")
        failed.refresh_from_db()
        self.assertEqual(failed.status, "ready")
        self.assertEqual(bytes(failed.pdf), b"%PDF-current")
        render_pdf.assert_called_once()

        self.client.post(
            selection_url, {**payload, "action": "send", "ids": [ready.pk, foreign.pk]}
        )
        ready.refresh_from_db()
        self.assertEqual(ready.status, "ready")
        self.client.post(
            selection_url,
            {**payload, "action": "send", "scope": "all", "ids": [failed.pk]},
        )
        ready.refresh_from_db()
        failed.refresh_from_db()
        self.assertEqual(ready.status, "pending")
        self.assertTrue(ready.batch.snapshot["send_email"])
        self.assertEqual(failed.status, "ready")

    @patch(
        "partner_programs.services.certificates.render_pdf", return_value=b"%PDF-updated"
    )
    def test_journal_refresh_preserves_sent_pdf_link_and_retries_only_filtered_failures(
        self, render_pdf
    ):
        delivered = self.make_row(status="sent")
        original_token = delivered.download_token
        delivered.sent_at = timezone.now()
        delivered.save(update_fields=["sent_at"])
        failed = self.make_row(user=create_user(), status="failed", pdf=None)
        excluded = self.make_row(user=create_user(), status="failed", pdf=None)
        excluded.name = "Другая запись"
        excluded.save(update_fields=["name"])

        data = self.save_payload(title="Новый заголовок", visible_title="on")
        self.assertRedirects(
            self.client.post(self.path("settings"), data), self.path("settings")
        )
        pdf_url = self.path("pdf", self.program, delivered.pk)
        response = self.client.post(pdf_url, {"revision": 1}, follow=True)
        self.assertContains(response, "Настройки изменены другим организатором.")
        render_pdf.assert_not_called()

        response = self.client.post(pdf_url, {"revision": 2})
        self.assertEqual(response.content, b"%PDF-updated")
        delivered.refresh_from_db()
        self.assertEqual(delivered.download_token, original_token)
        self.assertEqual(delivered.status, "sent")
        self.assertIsNotNone(delivered.sent_at)

        payload = {"status": "pdf_failed", "search": "Крылова", "revision": 2}
        response = self.client.post(self.path("journal_retry"), payload, follow=True)
        self.assertContains(response, "Подтвердите повтор обработки.")
        response = self.client.post(
            self.path("journal_retry"), {**payload, "confirm": "yes"}, follow=True
        )
        self.assertContains(response, "Поставлено в очередь на повтор: 1.")
        failed.refresh_from_db()
        excluded.refresh_from_db()
        self.assertEqual(failed.status, "pending")
        self.assertEqual(excluded.status, "failed")
