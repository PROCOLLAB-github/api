import io

from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase
from django.urls import reverse
from openpyxl import load_workbook

from partner_programs.models import ProgramAttentionReminder, ProgramAttentionReminderBatch
from partner_programs.services.attention_actions import preview_reminder
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import create_user
from partner_programs.tests.test_case_fields import create_case_field
from partner_programs.tests.test_project_analytics_attention_api import ProjectAnalyticsAttentionFixture

TEAMS = "participants-without-team"
VISITS = "participants-without-visit"
WORKS = "projects-awaiting-evaluation"


class ProgramAttentionAdminTests(ProjectAnalyticsAttentionFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.manager.is_staff = True
        cls.manager.is_active = True
        cls.manager.save(update_fields=["is_staff", "is_active"])
        permission = Permission.objects.get(codename="change_partnerprogram")
        cls.manager.user_permissions.add(permission)
        cls.group, _ = Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)
        cls.manager.groups.add(cls.group)

    def setUp(self):
        super().setUp()
        self.client = Client()
        self.client.force_login(self.manager)
        self.path = reverse("admin:program_attention", args=[self.program.pk])

    def post(self, action, category=TEAMS, **data):
        return self.client.post(self.path, {"category": category, "action": action, **data})

    def test_case_summary_matches_project_analytics_and_keeps_case_names_literal(self):
        empty = self.client.get(self.path, {"export": "cases"})
        self.assertContains(empty, "Нет данных для выгрузки", status_code=400)
        create_case_field(self.program, options=["=A1", "Второй"])
        self.work()
        self.work(submitted=False)
        self.work(program=self.other_program)
        result = self.client.get(self.path, {"export": "cases"})
        self.assertEqual(result.status_code, 200)
        self.assertIn("no-store", result.headers["Cache-Control"])
        sheet = load_workbook(io.BytesIO(result.content)).active
        self.assertEqual(sheet.title, "Кейсы")
        self.assertEqual(sheet["A2"].data_type, "s")
        self.assertEqual(list(sheet.values), [
            ("Кейс", "Проекты", "Сдано", "Участники"),
            ("=A1", 0, 0, 0),
            ("Второй", 0, 0, 0),
            ("Без выбранного кейса", 2, 1, 0),
        ])

    def test_case_summary_omits_inapplicable_submission_and_empty_without_case(self):
        create_case_field(self.program, options=["Первый"])
        self.program.is_competitive = False
        self.program.save(update_fields=["is_competitive"])
        result = self.client.get(self.path, {"export": "cases"})
        sheet = load_workbook(io.BytesIO(result.content)).active
        self.assertEqual(list(sheet.values), [("Кейс", "Проекты", "Участники"), ("Первый", 0, 0)])
        # Simulate a row persisted by an earlier release.
        type(self.program).objects.filter(pk=self.program.pk).update(solution_storage_mode="solution")
        self.assertEqual(self.client.get(self.path, {"export": "cases"}).status_code, 404)

    def test_admin_can_export_selected_or_all_with_search_and_exclusions(self):
        first, second = [self.participant(first_name="Attention").user for _ in range(2)]
        third = self.participant(first_name="Other").user
        self.participant(program=self.other_program, first_name="Attention")
        page = self.client.get(self.path, {"category": TEAMS, "search": "Attention"})
        self.assertContains(page, f'value="{first.pk}"')
        self.assertNotContains(page, f'name="row_ids" value="{third.pk}"')
        for mode, expected in (("selected", first), ("all", second)):
            with self.subTest(mode=mode):
                export = self.post("export", mode=mode, search="Attention", row_ids=[first.pk])
                self.assertEqual(export.status_code, 200)
                rows = list(load_workbook(io.BytesIO(export.content)).active.values)
                self.assertEqual([row[0] for row in rows[1:]], [expected.pk])
        self.assertFalse(ProgramAttentionReminderBatch.objects.exists())

    def test_admin_preview_and_confirm_only_checked_recipients_are_excluded(self):
        keep = self.participant().user
        exclude = self.participant().user
        response = self.post("preview", VISITS, mode="all")
        self.assertContains(response, keep.email)
        self.assertContains(response, exclude.email)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertFalse(ProgramAttentionReminderBatch.objects.exists())
        preview = response.context["preview"]
        data = {"token": preview["token"], "exclusion_token": preview["exclusion_token"]}
        invalid = self.post("confirm", VISITS, **data, excluded_recipient_ids=[keep.pk, exclude.pk])
        self.assertContains(invalid, "Оставьте хотя бы одного получателя.", status_code=400)
        self.assertFalse(ProgramAttentionReminderBatch.objects.exists())
        for _ in range(2):
            confirmed = self.post("confirm", VISITS, **data, excluded_recipient_ids=[exclude.pk])
            self.assertContains(confirmed, "Напоминаний создано: 1")
        self.assertEqual(ProgramAttentionReminderBatch.objects.count(), 1)
        self.assertEqual(ProgramAttentionReminder.objects.get().recipient_id, keep.pk)

    def test_team_and_unassigned_work_lists_only_offer_export(self):
        self.participant()
        self.work()
        for category in (TEAMS, WORKS):
            with self.subTest(category=category):
                page = self.client.get(self.path, {"category": category})
                self.assertContains(page, "Скачать Excel")
                self.assertNotContains(page, "Проверить получателей")
        self.assertEqual(self.post("preview", mode="all").status_code, 400)
        self.assertEqual(self.post("confirm").status_code, 400)
        self.assertEqual(self.post("preview", VISITS, mode="unknown").status_code, 400)
        self.assertEqual(self.post("preview", VISITS).status_code, 400)
        self.assertFalse(ProgramAttentionReminderBatch.objects.exists())

    def test_submitted_draft_is_absent_from_waiting_list_export_and_preview(self):
        draft = self.work(name="Hidden submitted draft", draft=True)
        ready = self.work(name="Ready work")
        self.assignment(draft)
        self.assignment(ready)

        page = self.client.get(self.path, {"category": WORKS})
        self.assertContains(page, ready.project.name)
        self.assertNotContains(page, draft.project.name)
        export = self.post("export", WORKS, mode="all")
        self.assertEqual(export.status_code, 200)
        rows = list(load_workbook(io.BytesIO(export.content)).active.values)
        self.assertEqual([row[0] for row in rows[1:]], [ready.pk])
        preview = self.post("preview", WORKS, mode="all")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["preview"]["selected_count"], 1)

    def test_admin_rejects_mixed_assigned_and_unassigned_works(self):
        assigned, unassigned = self.work(), self.work()
        self.assignment(assigned)
        selection = {
            "mode": "selected",
            "ids": [assigned.pk, unassigned.pk],
            "excluded_ids": [],
        }
        legacy_preview = preview_reminder(
            self.program, WORKS, self.manager, {"search": "", "selection": selection}
        )
        self.assertEqual(legacy_preview["without_assignments_count"], 1)
        mixed_preview = self.post("preview", WORKS, mode="selected", row_ids=selection["ids"])
        self.assertContains(mixed_preview, "у всех выбранных работ", status_code=400)
        mixed_confirmation = self.post("confirm", WORKS, token=legacy_preview["token"])
        self.assertContains(mixed_confirmation, "у всех выбранных работ", status_code=400)
        self.assertFalse(ProgramAttentionReminderBatch.objects.exists())
        assignment = self.assignment(unassigned)
        preview = self.post("preview", WORKS, mode="selected", row_ids=selection["ids"])
        self.assertEqual(preview.status_code, 200)
        assignment.delete()
        stale_confirmation = self.post("confirm", WORKS, token=preview.context["preview"]["token"])
        self.assertContains(stale_confirmation, "у всех выбранных работ", status_code=400)
        self.assertFalse(ProgramAttentionReminderBatch.objects.exists())
        preview = self.post("preview", WORKS, mode="selected", row_ids=[assigned.pk])
        self.assertEqual(preview.status_code, 200)
        token = preview.context["preview"]["token"]
        confirmation = self.post("confirm", WORKS, token=token)
        self.assertContains(confirmation, "Напоминаний создано: 1")

    def test_admin_requires_change_access_program_scope_and_csrf(self):
        self.assertEqual(
            self.client.get(reverse("admin:program_attention", args=[self.other_program.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("admin:program_attention", args=[self.other_program.pk]),
                            {"export": "cases"}).status_code, 404
        )
        outsider = create_user(is_staff=True, is_active=True)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.path, {"export": "cases"}).status_code, 403)
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.assertEqual(self.post("export", mode="all").status_code, 403)
        self.expert.is_staff = True
        self.expert.save(update_fields=["is_staff"])
        self.expert.groups.add(self.group)
        self.expert.user_permissions.add(Permission.objects.get(codename="change_partnerprogram"))
        self.client.force_login(self.expert)
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.assertEqual(self.post("export", mode="all").status_code, 403)
        secure_client = Client(enforce_csrf_checks=True)
        secure_client.force_login(self.manager)
        self.assertEqual(secure_client.post(self.path, {"action": "confirm"}).status_code, 403)
        self.assertFalse(ProgramAttentionReminderBatch.objects.exists())
