from datetime import datetime

from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramUserProfile
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_user,
)
from project_rates.tests.helpers import create_rate_expert


@override_settings(NEXTGEN_SURFACE_ENABLED=False)
class ProgramParticipantRegistrationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True, password=None)
        cls.program = create_partner_program(data_schema={
            "team": {"name": "Название команды", "type": "text"},
            "student": {"name": "Учитесь ли вы?"},
            "malformed_field": ["Старая схема"],
            "absent_answer": {"name": "Вопрос без сохранённого ответа"},
        })
        cls.program.managers.add(cls.manager)
        cls.participant = create_user(
            password=None, is_active=True, first_name="Анна", last_name="Тестова",
            email="anna-production-fixture@example.invalid",
        )
        cls.answers = {
            "team": "Первая строка\nВторая строка <b>как текст</b>",
            "student": False,
            "malformed_field": 0,
            "removed_field": ["Вариант 1", "Вариант 2"],
            "nested": {"details": [1, True]},
            "blank": "",
            "password": "legacy-account-secret-marker",
        }
        cls.registration = create_program_member(cls.program, user=cls.participant, data=cls.answers)
        cls.foreign_program = create_partner_program()
        cls.foreign = create_program_member(cls.foreign_program, data={"private": "Чужой ответ"})
        cls.orphan = PartnerProgramUserProfile.objects.create(
            partner_program=cls.program, user=None, partner_program_data={"removed": "Старый ответ"}
        )

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)

    def list_url(self, program=None):
        return reverse("partner_programs:management-participants", args=[(program or self.program).pk])

    def answers_url(self, registration=None, program=None):
        return reverse("partner_programs:management-participant-answers", args=[
            (program or self.program).pk, (registration or self.registration).pk,
        ])

    @staticmethod
    def admin_url(registration):
        return reverse("admin:partner_programs_partnerprogramuserprofile_change", args=[registration.pk])

    def test_selection_reuses_list_scope_and_filters_across_pages(self):
        url = self.list_url() + "selection/"
        for query in ({}, {"search": "production-fixture"}, {"activity": "never"},
                      {"order": "activity_desc"}, {"region_scope": "without_region"}):
            with self.subTest(query=query):
                page = self.api.get(self.list_url(), query)
                selected = self.api.get(url, {**query, "limit": 1, "offset": 1})
                self.assertEqual(selected.status_code, 200)
                self.assertEqual(selected["Cache-Control"], "private, no-store")
                self.assertEqual(selected.data, {"ids": [r["id"] for r in page.data["results"]]})
                self.assertNotIn(self.foreign.pk, selected.data["ids"])
        self.assertEqual(self.api.get(url, {"region_scope": "selected"}).status_code, 400)
        self.assertEqual(self.api.post(url, {}).status_code, 405)
        self.api.force_authenticate(self.participant)
        self.assertEqual(self.api.get(url).status_code, 403)

    def test_answer_flag_matches_visible_rows_without_returning_contents(self):
        for data in ({}, {"password": "secret", "Password_Confirm": "secret"},
                     {"old": False}, "Старый текст", []):
            with self.subTest(data=data):
                self.orphan.partner_program_data = data
                self.orphan.save(update_fields=["partner_program_data"])
                answers = self.api.get(self.answers_url(self.orphan)).data["answers"]
                rows = self.api.get(self.list_url()).data["results"]
                row = next(item for item in rows if item["id"] == self.orphan.pk)
                self.assertIs(row["has_registration_answers"], bool(answers))
                self.assertNotIn("partner_program_data", row)
                self.assertNotIn("secret", str(row))

    def test_search_and_pagination_are_scoped_and_list_excludes_answers(self):
        page = self.api.get(self.list_url(), {"limit": 1})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Cache-Control"], "private, no-store")
        self.assertEqual(page.data["count"], 2)
        self.assertEqual(page.data["results"][0]["id"], self.orphan.pk)
        self.assertEqual(page.data["results"][0]["full_name"], "Аккаунт удалён")
        self.assertIsNone(page.data["results"][0]["email"])
        self.assertNotIn("answers", page.data["results"][0])
        next_page = self.api.get(self.list_url(), {"limit": 1, "offset": 1})
        self.assertEqual(next_page.data["results"][0]["id"], self.registration.pk)
        for term in ("Анна Тестова", "Тестова Анна", "production-fixture"):
            with self.subTest(search=term):
                result = self.api.get(self.list_url(), {"search": term})
                self.assertEqual(result.data["count"], 1)
                self.assertEqual(result.data["results"][0]["id"], self.registration.pk)
        self.assertEqual(self.api.get(self.list_url(), {"limit": 101}).status_code, 400)

    def test_activity_orders_and_missing_filters_are_stable_across_pages(self):
        same_activity = datetime.fromisoformat("2026-10-19T15:00:00+00:00")
        type(self.participant).objects.filter(pk=self.participant.pk).update(
            region="Москва", last_activity=same_activity,
        )
        other = create_user(password=None, city="Казань")
        type(other).objects.filter(pk=other.pk).update(last_activity=same_activity)
        tied = create_program_member(self.program, user=other)
        unvisited = create_program_member(self.program, user=create_user(password=None))
        creation_order = [self.registration.pk, self.orphan.pk, tied.pk, unvisited.pk]
        for order, expected in (
            ("registration", creation_order),
            ("activity_desc", [self.registration.pk, tied.pk, self.orphan.pk, unvisited.pk]),
            ("activity_asc", [self.orphan.pk, unvisited.pk, self.registration.pk, tied.pk]),
        ):
            with self.subTest(order=order):
                result = self.api.get(self.list_url(), {"order": order})
                self.assertEqual([row["id"] for row in result.data["results"]], expected)
                page = self.api.get(self.list_url(), {"order": order, "limit": 1, "offset": 1})
                self.assertEqual([row["id"] for row in page.data["results"]], expected[1:2])
                self.assertEqual(page.data["total_count"], 4)

        active = self.api.get(self.list_url(), {"activity": "active", "order": "activity_desc"})
        self.assertEqual([row["id"] for row in active.data["results"]], [self.registration.pk, tied.pk])
        for activity in ("inactive", "never"):
            result = self.api.get(self.list_url(), {
                "activity": activity, "order": "activity_asc", "region_scope": "without_region",
            })
            self.assertEqual([row["id"] for row in result.data["results"]], [self.orphan.pk, unvisited.pk])
            self.assertCountEqual(result.data["region_options"], ["Казань", "Москва"])
            for row in result.data["results"]:
                self.assertIsNone(row["region"])
                self.assertIsNone(row["last_activity"])

    def test_legacy_labels_values_and_removed_fields_are_preserved(self):
        response = self.api.get(self.answers_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        answers = {answer["key"]: (answer["label"], answer["text"]) for answer in response.data["answers"]}
        self.assertEqual(answers, {
            "team": ("Название команды", self.answers["team"]),
            "student": ("Учитесь ли вы?", "Нет"),
            "malformed_field": (None, "0"),
            "removed_field": (None, "Вариант 1, Вариант 2"),
            "nested": (None, '{"details": [1, true]}'),
            "blank": (None, "—"),
        })
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.partner_program_data, self.answers)

    def test_answers_support_empty_or_non_dictionary_legacy_payloads(self):
        for data, expected in (({}, []), ("Старый текст", [
            {"key": None, "label": None, "text": "Старый текст"},
        ])):
            with self.subTest(data=data):
                self.orphan.partner_program_data = data
                self.orphan.save(update_fields=["partner_program_data"])
                response = self.api.get(self.answers_url(self.orphan))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data["answers"], expected)

    def test_participant_expert_other_manager_and_staff_without_permission_cannot_read(self):
        expert = create_rate_expert(program=self.program)
        other_manager = create_user(is_active=True, password=None)
        unprivileged_staff = create_user(is_staff=True, is_active=True, password=None)
        self.foreign_program.managers.add(other_manager)
        for user in (self.participant, expert, other_manager, unprivileged_staff, None):
            with self.subTest(user=user):
                self.api.force_authenticate(user)
                for url in (self.list_url(), self.answers_url()):
                    self.assertEqual(self.api.get(url).status_code, 403 if user else 401)

    def test_registration_id_cannot_cross_programs_and_methods_are_read_only(self):
        self.assertEqual(self.api.get(self.answers_url(self.foreign)).status_code, 404)
        self.assertEqual(self.api.get(self.list_url(self.foreign_program)).status_code, 403)
        for url in (self.list_url(), self.answers_url()):
            self.assertEqual(self.api.post(url, {}).status_code, 405)

    def test_admin_entry_list_and_answer_detail_use_the_same_records(self):
        admin = Client()
        admin.force_login(create_user(is_active=True, is_staff=True, is_superuser=True, password=None))
        program_url = reverse("admin:partner_programs_partnerprogram_change", args=[self.program.pk])
        list_url = reverse("admin:partner_programs_partnerprogramuserprofile_changelist")
        params = {"partner_program__id__exact": self.program.pk, "q": "production-fixture"}
        self.assertContains(admin.get(program_url), "Участники и анкеты")
        listing = admin.get(list_url, params)
        self.assertContains(listing, "Анна Тестова")
        self.assertNotContains(listing, self.foreign.user.email)
        form = admin.get(self.admin_url(self.registration))
        self.assertContains(form, "Ответы анкеты")
        for label in ("Название команды", "Учитесь ли вы?", "Вариант 1, Вариант 2", "removed_field"):
            self.assertContains(form, label)
        self.assertContains(form, "Вторая строка &lt;b&gt;как текст&lt;/b&gt;")
        self.assertNotContains(form, "Вопрос без сохранённого ответа")

    def test_scoped_staff_access_is_identical_on_both_surfaces(self):
        scoped = create_rate_expert(program=self.program)
        scoped.is_active = scoped.is_staff = True
        scoped.save(update_fields=["is_active", "is_staff"])
        group = Group.objects.create(name=SCOPED_ADMIN_GROUP)
        group.permissions.add(Permission.objects.get(codename="view_partnerprogramuserprofile"))
        scoped.groups.add(group)

        self.api.force_authenticate(scoped)
        self.assertEqual(self.api.get(self.answers_url()).status_code, 200)
        self.assertEqual(self.api.get(self.answers_url(self.foreign, self.foreign_program)).status_code, 403)

        managed = create_partner_program()
        managed.managers.add(scoped)
        managed_registration = create_program_member(managed, data={"team": "Назначенный организатор"})
        self.assertEqual(self.api.get(self.answers_url(managed_registration, managed)).status_code, 200)

        admin = Client()
        admin.force_login(scoped)
        answer_page = admin.get(self.admin_url(self.registration))
        self.assertContains(answer_page, "Название команды")
        self.assertNotContains(answer_page, "legacy-account-secret-marker")
        self.assertContains(admin.get(self.admin_url(managed_registration)), "Назначенный организатор")
        response = admin.get(self.admin_url(self.foreign))
        self.assertNotContains(response, "Чужой ответ", status_code=302)
