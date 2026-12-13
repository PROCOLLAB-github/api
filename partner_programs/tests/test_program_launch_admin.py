from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from partner_programs.models import (
    PartnerProgram,
    PartnerProgramFieldValue,
    PartnerProgramUserProfile,
)
from partner_programs.services.program_launch import DATE_FIELDS
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_program_project,
    create_user,
)
from project_rates.tests.helpers import create_rate_expert


@override_settings(NEXTGEN_SURFACE_ENABLED=False, PROGRAM_SOLUTIONS_ENABLED=False)
class ProgramLaunchAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True, is_staff=True, password=None)
        group = Group.objects.create(name=SCOPED_ADMIN_GROUP)
        group.permissions.add(
            *Permission.objects.filter(
                content_type__app_label="partner_programs",
                codename__in=("add_partnerprogram", "change_partnerprogram"),
            )
        )
        cls.manager.groups.add(group)

    def setUp(self):
        self.client.force_login(self.manager)

    @staticmethod
    def url(action, *args):
        return reverse(f"admin:partner_programs_partnerprogram_{action}", args=args)

    def create_draft(self, *, program_format="case_championship"):
        response = self.client.post(
            self.url("add"),
            {
                "name": "Тестовая программа",
                "format": program_format,
                "idempotency_key": uuid4(),
            },
        )
        self.assertEqual(response.status_code, 302)
        return PartnerProgram.objects.get(created_by=self.manager)

    def save_basic(self, program, **values):
        url = self.url("launch_settings", program.pk, "basic")
        form = self.client.get(url).context["form"]
        data = {field.name: field.value() for field in form}
        data = {name: "" if value is None else value for name, value in data.items()}
        return self.client.post(url, {**data, **values})

    def date_payload(self, program):
        now = timezone.now().replace(microsecond=0)
        return {
            "expected_updated_at": program.datetime_updated.isoformat(),
            "datetime_started": (now + timedelta(days=1)).isoformat(),
            "datetime_registration_ends": (now + timedelta(days=2)).isoformat(),
            "datetime_project_submission_ends": (now + timedelta(days=3)).isoformat(),
            "datetime_evaluation_ends": (now + timedelta(days=4)).isoformat(),
            "datetime_finished": (now + timedelta(days=5)).isoformat(),
        }

    def make_ready(self, program):
        basic = self.save_basic(
            program,
            description="<p>Описание для участников</p>",
            registration_link="https://example.org/registration",
        )
        self.assertRedirects(basic, self.url("launch", program.pk))
        program.refresh_from_db()
        dates = self.client.post(
            self.url("launch_settings", program.pk, "dates"), self.date_payload(program)
        )
        self.assertRedirects(dates, self.url("launch", program.pk))
        program.refresh_from_db()
        if program.program_format == "case_championship":
            cases = self.client.post(
                self.url("launch_settings", program.pk, "cases"),
                {
                    "options": "Социальный вызов\nГородская среда",
                    "expected_updated_at": program.datetime_updated.isoformat(),
                },
            )
            self.assertRedirects(cases, self.url("launch", program.pk))
            program.refresh_from_db()

    def test_create_uses_shared_draft_creation_and_retries(self):
        page = self.client.get(self.url("add"))
        self.assertContains(page, "Создание программы")
        self.assertContains(page, "Кейс-чемпионат")
        self.assertNotContains(page, 'name="draft"')
        data = {
            "name": "  Кейс для школы  ",
            "format": "case_championship",
            "idempotency_key": page.context["form"].initial["idempotency_key"],
            "draft": "False",
        }
        response = self.client.post(self.url("add"), data)
        program = PartnerProgram.objects.get(created_by=self.manager)
        self.assertRedirects(response, self.url("change", program.pk))
        self.assertTrue(program.draft)
        self.assertTrue(program.launch_managed)
        self.assertEqual(program.name, "Кейс для школы")
        self.assertTrue(program.is_manager(self.manager))
        self.assertEqual(self.client.post(self.url("add"), data).url, response.url)
        self.assertEqual(
            PartnerProgram.objects.filter(created_by=self.manager).count(), 1
        )

    def test_preview_is_private_and_does_not_change_program_or_enroll_manager(self):
        program = self.create_draft(program_format="accelerator")
        self.make_ready(program)
        previous = program.datetime_updated
        preview = self.client.get(self.url("launch_preview", program.pk))
        self.assertContains(preview, "Предпросмотр для участника")
        self.assertContains(preview, "Описание для участников")
        self.assertContains(preview, "https://example.org/registration")
        self.assertIn("no-store", preview["Cache-Control"])
        self.assertEqual(
            self.client.post(self.url("launch_preview", program.pk)).status_code, 405
        )
        program.refresh_from_db()
        self.assertEqual(program.datetime_updated, previous)
        self.assertTrue(program.draft)
        self.assertFalse(
            PartnerProgramUserProfile.objects.filter(partner_program=program).exists()
        )

    def test_save_validates_urls_dates_and_stale_settings(self):
        program = self.create_draft(program_format="accelerator")
        url = self.url("launch_settings", program.pk, "dates")
        dates = self.date_payload(program)
        dates["datetime_finished"] = dates["datetime_started"]
        response = self.client.post(url, dates)
        self.assertContains(
            response, "Окончание программы должно быть позже начала", status_code=400
        )
        program.refresh_from_db()
        self.assertIsNone(program.datetime_finished)
        bad_url = self.save_basic(
            program, registration_link="ftp://example.org/registration"
        )
        self.assertContains(bad_url, "http", status_code=400)
        self.assertEqual(
            self.save_basic(
                program, registration_link="example.org/registration"
            ).status_code,
            400,
        )
        self.assertRedirects(
            self.save_basic(program, description="Описание"),
            self.url("launch", program.pk),
        )
        response = self.client.post(url, self.date_payload(program))
        self.assertEqual(response.status_code, 409)

    def test_publish_and_return_require_fresh_versions_and_preserve_answers(self):
        program = self.create_draft()
        launch = self.url("launch", program.pk)
        publish = self.url("publish", program.pk)
        unpublish = self.url("unpublish", program.pk)
        state = self.client.get(launch).context["state"]
        self.assertEqual(
            self.client.post(publish, {"revision": state["revision"]}).status_code, 400
        )
        self.make_ready(program)
        schema = program.data_schema
        answers = {"project": "Старый ответ", "custom": {"kept": True}}
        registration = create_program_member(program, data=answers)
        field = program.fields.get(name="case")
        case_value = PartnerProgramFieldValue.objects.create(
            program_project=create_program_project(program),
            field=field,
            value_text="Социальный вызов",
        )
        bad_cases = self.client.post(
            self.url("launch_settings", program.pk, "cases"),
            {
                "options": "Городская среда",
                "expected_updated_at": program.datetime_updated.isoformat(),
            },
        )
        self.assertEqual(bad_cases.status_code, 400)
        self.assertEqual(
            self.client.post(publish, {"revision": state["revision"]}).status_code, 409
        )
        ready = self.client.get(launch)
        self.assertContains(ready, "Готовность к публикации")
        self.assertContains(ready, "Опубликовать программу")
        self.assertEqual(self.client.get(publish).status_code, 405)
        response = self.client.post(
            publish, {"revision": ready.context["state"]["revision"]}
        )
        self.assertRedirects(response, launch)
        program.refresh_from_db()
        self.assertFalse(program.draft)

        confirmation = self.client.get(unpublish)
        self.assertContains(confirmation, "их ответы, проекты и оценки сохранятся")
        self.assertEqual(
            self.client.post(
                unpublish,
                {
                    "expected_updated_at": (
                        program.datetime_updated - timedelta(seconds=1)
                    ).isoformat(),
                },
            ).status_code,
            409,
        )
        program.refresh_from_db()
        self.assertFalse(program.draft)
        self.assertRedirects(
            self.client.post(
                unpublish,
                {
                    "expected_updated_at": confirmation.context["form"].initial[
                        "expected_updated_at"
                    ],
                },
            ),
            launch,
        )
        program.refresh_from_db()
        registration.refresh_from_db()
        case_value.refresh_from_db()
        self.assertTrue(program.draft)
        self.assertEqual(program.data_schema, schema)
        self.assertEqual(registration.partner_program_data, answers)
        self.assertEqual(case_value.value_text, "Социальный вызов")

    def test_publish_unpublish_and_settings_require_csrf(self):
        program = self.create_draft(program_format="accelerator")
        self.make_ready(program)
        secure_client = Client(enforce_csrf_checks=True)
        secure_client.force_login(self.manager)
        ready = secure_client.get(self.url("launch", program.pk))
        data = {"revision": ready.context["state"]["revision"]}
        self.assertEqual(
            secure_client.post(self.url("publish", program.pk), data).status_code, 403
        )
        self.assertEqual(
            secure_client.post(self.url("unpublish", program.pk), {}).status_code, 403
        )
        self.assertEqual(
            secure_client.post(
                self.url("launch_settings", program.pk, "basic"), {}
            ).status_code,
            403,
        )
        response = secure_client.post(
            self.url("publish", program.pk),
            data,
            HTTP_X_CSRFTOKEN=secure_client.cookies["csrftoken"].value,
        )
        self.assertRedirects(response, self.url("launch", program.pk))

    def test_scoped_expert_cannot_manage_foreign_program(self):
        other = create_partner_program()
        expert = create_rate_expert(program=other)
        expert.is_staff = True
        expert.save(update_fields=["is_staff"])
        expert.groups.add(Group.objects.get(name=SCOPED_ADMIN_GROUP))
        self.client.force_login(expert)
        for action, args in (
            ("launch", (other.pk,)),
            ("launch_preview", (other.pk,)),
            ("launch_settings", (other.pk, "cases")),
            ("unpublish", (other.pk,)),
        ):
            with self.subTest(action=action):
                self.assertIn(
                    self.client.get(self.url(action, *args)).status_code, (403, 404)
                )
        self.assertIn(
            self.client.post(self.url("publish", other.pk), {}).status_code, (403, 404)
        )

    def test_builtin_admin_editor_cannot_overwrite_launch_fields_or_save_as_new(self):
        program = self.create_draft(program_format="accelerator")
        self.make_ready(program)
        administrator = create_user(
            is_active=True, is_staff=True, is_superuser=True, password=None
        )
        self.client.force_login(administrator)
        change = self.url("change", program.pk)
        page = self.client.get(change)
        self.assertContains(page, "Настройки и публикация")
        self.assertNotContains(page, 'name="draft"')
        self.assertNotContains(page, 'name="registration_link"')
        self.assertContains(page, "Сертификаты")
        data = {
            "draft": "0",
            "name": "Подмена названия",
            "description": "Подмена описания",
            "registration_link": "https://example.org/replacement",
            "datetime_finished": "2020-01-01",
            "is_competitive": True,
            "projects_availability": "all_users",
            "max_project_rates": 4,
            "data_schema": '{"existing": "text"}',
            "managers": [self.manager.pk],
            "_save": "1",
        }
        for inline in page.context["inline_admin_formsets"]:
            formset = inline.formset
            data[f"{formset.prefix}-TOTAL_FORMS"] = formset.initial_form_count()
            data[f"{formset.prefix}-INITIAL_FORMS"] = formset.initial_form_count()
        self.assertEqual(
            self.client.post(change, {**data, "_saveasnew": "1"}).status_code, 400
        )
        response = self.client.post(change, data)
        self.assertEqual(response.status_code, 302)
        stored = PartnerProgram.objects.get(pk=program.pk)
        self.assertEqual(stored.max_project_rates, 4)
        self.assertTrue(stored.draft)
        for name in ("name", "description", "registration_link", *DATE_FIELDS):
            self.assertEqual(getattr(stored, name), getattr(program, name))
        self.assertEqual(PartnerProgram.objects.count(), 1)

    def test_reserved_case_definition_uses_the_dedicated_admin_editor(self):
        program = self.create_draft(program_format="accelerator")
        self.assertRedirects(
            self.client.post(
                self.url("launch_settings", program.pk, "cases"),
                {
                    "options": "Первый кейс",
                    "expected_updated_at": program.datetime_updated.isoformat(),
                },
            ),
            self.url("launch", program.pk),
        )
        field = program.fields.get(name="case")
        administrator = create_user(
            is_active=True, is_staff=True, is_superuser=True, password=None
        )
        self.client.force_login(administrator)
        for action in ("change", "delete"):
            href = reverse(
                f"admin:partner_programs_partnerprogramfield_{action}", args=[field.pk]
            )
            self.assertEqual(
                self.client.post(href, {"post": "yes", "options": "Подмена"}).status_code,
                403,
            )
        field.refresh_from_db()
        self.assertEqual(field.get_options_list(), ["Первый кейс"])
