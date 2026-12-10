from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from partner_programs.admin_registration import REGISTRATION_ADMIN_URL
from partner_programs.registration_models import ProgramRegistration
from partner_programs.services import native_registration as registration
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_user,
)


@override_settings(NEXTGEN_SURFACE_ENABLED=False)
class NativeRegistrationAdminTests(TestCase):
    field_id = "f" + "a" * 32

    @classmethod
    def setUpTestData(cls):
        group, _ = Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)
        group.permissions.add(Permission.objects.get(codename="change_partnerprogram"))
        cls.manager = create_user(is_staff=True, is_active=True)
        cls.manager.groups.add(group)
        cls.outside = create_user(is_staff=True, is_active=True)
        cls.outside.groups.add(group)
        cls.no_change = create_user(is_staff=True, is_active=True)
        cls.program = create_partner_program(draft=True)
        cls.program.managers.add(cls.manager, cls.no_change)
        cls.other = create_partner_program()
        cls.other.managers.add(cls.outside)

    def setUp(self):
        self.client.force_login(self.manager)
        self.url = reverse(REGISTRATION_ADMIN_URL, args=[self.program.pk])

    def payload(self, action, revision=0, *, label="Факультет", **overrides):
        data = {
            "action": action,
            "revision": revision,
            "mode": "native",
            "fields-TOTAL_FORMS": 1,
            "fields-INITIAL_FORMS": int(bool(revision)),
            "fields-0-id": self.field_id,
            "fields-0-label": label,
            "fields-0-type": "text",
            "fields-0-source": "own",
            "fields-0-ORDER": 1,
        }
        return {**data, **overrides}

    def config(self):
        return ProgramRegistration.objects.get(program=self.program)

    def test_preview_save_and_publish_are_separate_from_program_publication(self):
        change_page = self.client.get(
            reverse(
                "admin:partner_programs_partnerprogram_change", args=[self.program.pk]
            )
        )
        self.assertContains(change_page, self.url)
        page = self.client.get(self.url)
        self.assertContains(page, "Программа в черновике.")
        self.assertContains(
            page,
            reverse(
                "admin:partner_programs_partnerprogram_launch_settings",
                args=[self.program.pk, "basic"],
            ),
        )
        preview = self.client.post(
            self.url,
            self.payload("preview", **{"fields-0-help_text": "<b>Подсказка</b>"}),
        )
        self.assertContains(preview, "Предпросмотр анкеты участника")
        self.assertContains(preview, "&lt;b&gt;Подсказка&lt;/b&gt;")
        self.assertNotContains(preview, "<b>Подсказка</b>")
        self.assertFalse(
            ProgramRegistration.objects.filter(program=self.program).exists()
        )
        self.assertRedirects(self.client.post(self.url, self.payload("save")), self.url)
        self.assertIsNone(self.config().published)
        self.assertRedirects(
            self.client.post(self.url, self.payload("publish", 1)), self.url
        )
        self.assertEqual(self.config().published["fields"][0]["label"], "Факультет")
        self.assertEqual(self.config().published_version, 1)
        self.program.refresh_from_db()
        self.assertTrue(self.program.draft)
        self.assertRedirects(
            self.client.post(self.url, self.payload("save", 2, label="Отделение")),
            self.url,
        )
        self.assertEqual(self.config().draft["fields"][0]["label"], "Отделение")
        self.assertEqual(self.config().published["fields"][0]["label"], "Факультет")

    def test_interactive_preview_and_materials_redirect_require_valid_save(self):
        response = self.client.post(
            self.url, self.payload("preview", **{"fields-0-required": "on"})
        )
        preview = response.context["preview"][self.field_id]
        self.assertTrue(preview.field.required)
        self.assertFalse(preview.field.disabled)
        self.assertNotContains(response, 'name="preview-' + self.field_id + '" disabled')
        self.assertFalse(ProgramRegistration.objects.filter(program=self.program).exists())

        materials = reverse("admin:program_materials", args=[self.program.pk])
        bad_save = self.client.post(
            self.url, self.payload("save_and_materials", **{"fields-0-type": "invalid"})
        )
        self.assertEqual(bad_save.status_code, 400)
        self.assertFalse(ProgramRegistration.objects.filter(program=self.program).exists())
        self.assertRedirects(
            self.client.post(self.url, self.payload("save_and_materials")), materials
        )
        self.assertIsNone(self.config().published)
        self.assertContains(self.client.get(self.url + "?preview=1"), "Факультет")
        self.assertEqual(self.config().revision, 1)

    def test_stale_revision_keeps_pending_changes_and_imported_options(self):
        self.assertRedirects(
            self.client.post(self.url, self.payload("save", label="Соседний черновик")),
            self.url,
        )
        response = self.client.post(
            self.url,
            self.payload(
                "save",
                label="Несохранённый вопрос",
                **{
                    "fields-0-type": "select",
                    "fields-0-options_file": SimpleUploadedFile(
                        "options.csv", "Москва\nТула\n".encode("utf-8")
                    ),
                },
            ),
        )
        self.assertContains(
            response, "Анкета изменена другим организатором", status_code=409
        )
        self.assertContains(response, "Несохранённый вопрос", status_code=409)
        self.assertContains(response, "Москва\nТула", status_code=409)
        self.assertEqual(response.context["form"]["revision"].value(), "0")
        self.assertEqual(self.config().revision, 1)
        self.assertEqual(self.config().draft["fields"][0]["label"], "Соседний черновик")

    def test_add_and_import_leave_editor_changes_unsaved(self):
        added = self.client.post(
            self.url,
            self.payload("add", **{"fields-0-help_text": "Ваш факультет"}),
        )
        self.assertContains(added, 'name="fields-1-label"')
        self.assertContains(added, "Ваш факультет")
        imported = self.client.post(
            self.url,
            self.payload(
                "import",
                **{
                    "fields-0-type": "select",
                    "fields-0-options_file": SimpleUploadedFile(
                        "options.csv", '"Один\nвариант"\nДва\n'.encode("utf-8")
                    ),
                },
            ),
        )
        self.assertContains(imported, "Импортировано вариантов: 2.")
        self.assertFalse(
            ProgramRegistration.objects.filter(program=self.program).exists()
        )
        options = imported.context["fields"].forms[0]["options"].value()
        self.assertRedirects(
            self.client.post(
                self.url,
                self.payload(
                    "save", **{"fields-0-type": "select", "fields-0-options": options}
                ),
            ),
            self.url,
        )
        self.assertEqual(
            self.config().draft["fields"][0]["options"], ["Один\nвариант", "Два"]
        )

    def test_archiving_requires_confirmation_and_preserves_both_kinds_of_answers(self):
        self.program.draft = False
        self.program.save(update_fields=["draft"])
        legacy = create_program_member(self.program, data={"faculty": "Старый ответ"})
        self.assertRedirects(
            self.client.post(self.url, self.payload("publish")), self.url
        )
        participant = create_user(is_active=True)
        registration.enroll(
            self.program.pk,
            participant,
            {"version": 1, "answers": {self.field_id: "Новый ответ"}},
        )
        archive = self.payload("publish", 1, **{"fields-0-DELETE": "on"})
        response = self.client.post(self.url, archive)
        self.assertContains(response, "Подтвердите архивирование полей", status_code=400)
        self.assertEqual(self.config().published["fields"][0]["id"], self.field_id)
        self.assertRedirects(
            self.client.post(self.url, {**archive, "confirm_archive": "on"}), self.url
        )
        self.assertFalse(self.config().published["fields"])
        legacy.refresh_from_db()
        profile = self.program.partner_program_profiles.get(user=participant)
        self.assertEqual(legacy.partner_program_data, {"faculty": "Старый ответ"})
        self.assertEqual(profile.partner_program_data, {self.field_id: "Новый ответ"})
        self.assertEqual(profile.registration_schema["fields"][0]["label"], "Факультет")

    def test_external_mode_uses_existing_program_settings(self):
        data = self.payload("publish", mode="external")
        invalid = self.client.post(self.url, data)
        self.assertContains(
            invalid, "Укажите внешнюю ссылку регистрации", status_code=400
        )
        self.assertContains(invalid, "Факультет", status_code=400)
        self.program.registration_link = "https://example.org/signup"
        self.program.save(update_fields=["registration_link"])
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.assertEqual(self.config().published["mode"], "external")
        self.program.refresh_from_db()
        self.assertEqual(self.program.registration_link, "https://example.org/signup")
        self.assertTrue(self.program.draft)

    def test_editor_requires_both_change_permission_and_program_scope(self):
        other_url = reverse(REGISTRATION_ADMIN_URL, args=[self.other.pk])
        for url in (other_url, self.url):
            if url == self.url:
                self.client.force_login(self.no_change)
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(
                    self.client.post(url, self.payload("publish")).status_code, 403
                )
        self.assertFalse(ProgramRegistration.objects.exists())

    def test_https_forms_require_csrf_and_keep_same_origin_referer(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.manager)
        page = browser.get(self.url, secure=True)
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        self.assertIn("no-store", page["Cache-Control"])
        data = self.payload("save")
        self.assertEqual(browser.post(self.url, data, secure=True).status_code, 403)
        data["csrfmiddlewaretoken"] = browser.cookies["csrftoken"].value
        self.assertEqual(
            browser.post(
                self.url, data, secure=True, HTTP_REFERER="https://other.example/"
            ).status_code,
            403,
        )
        response = browser.post(
            self.url, data, secure=True, HTTP_REFERER="https://testserver" + self.url
        )
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertIsNone(self.config().published)
