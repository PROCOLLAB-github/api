from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch

from tablib import Dataset
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient

from partner_programs.models import ParticipantExportJob
from partner_programs.services import participant_export_jobs as jobs
from partner_programs.tests.helpers import create_partner_program, create_program_member, create_user


DISPATCH_PATH = "partner_programs.services.participant_export_jobs.dispatch_export"


class ParticipantExportJobTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.program = create_partner_program(data_schema={
            "team": {"name": "Название команды"},
            "password": {"name": "Служебное поле"},
            "accepted": {"name": "Подтверждение"},
        })
        cls.manager = create_user(password=None, is_active=True)
        cls.other_manager = create_user(password=None, is_active=True)
        cls.program.managers.add(cls.manager, cls.other_manager)
        cls.participant = create_user(
            password=None, is_active=True, first_name="Анна", last_name="Тестова",
            email="first-export-fixture@example.invalid",
        )
        cls.registration = create_program_member(cls.program, user=cls.participant, data={
            "team": "=Строка, не формула\nВторая строка",
            "accepted": False,
            "retired_count": 0,
            "password": "hidden-secret-marker",
        })
        create_program_member(cls.program, data={"team": "Другая строка"})
        cls.foreign = create_partner_program()
        create_program_member(cls.foreign, data={"team": "Чужая программа"})

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)

    def queue_url(self, program=None):
        return reverse("partner_programs:participant-export-jobs", args=[(program or self.program).pk])

    def selection_url(self):
        return reverse("partner_programs:participant-export-selection-jobs", args=[self.program.pk])

    def job_url(self, job, *, download=False):
        name = "participant-export-download" if download else "participant-export-job"
        return reverse("partner_programs:" + name, args=[self.program.pk, job.pk])

    def enqueue(self, search=""):
        with patch(DISPATCH_PATH) as dispatch, self.captureOnCommitCallbacks(execute=True):
            response = self.api.post(self.queue_url(), {"query": {"search": search}}, format="json")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        job = ParticipantExportJob.objects.get(pk=response.data["id"])
        dispatch.assert_called_once_with(job.pk)
        self.assertEqual(job.status, jobs.QUEUED)
        self.assertIsNone(job.content)
        return job

    def test_queue_reuses_matching_job_and_rejects_different_scope(self):
        self.assertIsNone(self.api.get(self.queue_url()).data["job"])
        job = self.enqueue("  Тестова Анна  ")
        self.assertEqual(job.search, "Тестова Анна")
        with patch(DISPATCH_PATH) as dispatch, self.captureOnCommitCallbacks(execute=True):
            repeat = self.api.post(self.queue_url(), {"query": {"search": "Тестова Анна"}}, format="json")
            conflict = self.api.post(self.queue_url(), {"query": {"search": ""}}, format="json")
        self.assertEqual(repeat.data["id"], str(job.pk))
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(ParticipantExportJob.objects.count(), 1)
        dispatch.assert_not_called()
        self.assertEqual(self.api.get(self.job_url(job, download=True)).status_code, 409)

    def test_filtered_download_preserves_answers_and_xlsx_contract(self):
        job = self.enqueue("first-export-fixture")
        self.assertTrue(jobs.process_export_job(job.pk))
        latest = self.api.get(self.queue_url()).data["job"]
        self.assertEqual(latest, {"id": str(job.pk), "status": "ready", "detail": ""})
        response = self.api.get(self.job_url(job, download=True))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertIn(f"program-{self.program.pk}-participants.xlsx", response["Content-Disposition"])
        book = load_workbook(BytesIO(response.content))
        self.assertEqual(book.sheetnames, ["Участники", "Анкеты"])
        self.assertEqual(book["Участники"].freeze_panes, "C2")
        self.assertEqual(book["Участники"].auto_filter.ref, "A1:F2")
        self.assertEqual(book["Участники"].max_row, 2)
        self.assertEqual(book["Участники"]["C2"].value, self.participant.email)
        self.assertEqual(book["Участники"]["E2"].number_format, "dd.mm.yyyy hh:mm")
        answers = {row[2].value: row[3] for row in list(book["Анкеты"].rows)[1:]}
        self.assertEqual(set(answers), {"Название команды", "Подтверждение", "retired_count"})
        self.assertEqual(answers["Название команды"].value, "=Строка, не формула\nВторая строка")
        self.assertEqual(answers["Название команды"].data_type, "s")
        self.assertEqual(answers["Подтверждение"].value, "Нет")
        self.assertEqual(answers["retired_count"].value, "0")
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.partner_program_data["password"], "hidden-secret-marker")

    def test_selected_export_intersects_filters_and_ignores_foreign_ids(self):
        registrations = type(self.registration).objects
        foreign_registration = registrations.get(partner_program=self.foreign)
        other_registration = registrations.filter(partner_program=self.program).exclude(
            pk=self.registration.pk
        ).get()
        for selection in (
            {"selected_participant_ids": [self.registration.pk, foreign_registration.pk]},
            {"excluded_participant_ids": [
                other_registration.pk,
            ]},
        ):
            with self.subTest(selection=selection), patch(DISPATCH_PATH):
                response = self.api.post(
                    self.selection_url(), {"query": {}, **selection}, format="json"
                )
                self.assertEqual(response.status_code, 202, response.data)
                job = ParticipantExportJob.objects.get(pk=response.data["id"])
                # The pre-release filter parser rejects this envelope on rollback.
                self.assertFalse(jobs.ParticipantFilters(data=job.filters).is_valid())
                self.assertTrue(jobs.process_export_job(job.pk))
                download = self.api.get(self.job_url(job, download=True))
                book = load_workbook(BytesIO(download.content))
                self.assertEqual(book["Участники"].max_row, 2)
                self.assertEqual(book["Участники"]["C2"].value, self.participant.email)

    def test_empty_or_mixed_scope_does_not_fall_back_to_full_export(self):
        for selection in (
            {"selected_participant_ids": []},
            {"selected_participant_ids": [1], "excluded_participant_ids": [2]},
        ):
            response = self.api.post(
                self.selection_url(), {"query": {}, **selection}, format="json"
            )
            self.assertEqual(response.status_code, 400, response.data)
        wrong_route = self.api.post(
            self.queue_url(), {"query": {}, "selected_participant_ids": [1]}, format="json"
        )
        self.assertEqual(wrong_route.status_code, 400, wrong_route.data)
        self.assertFalse(ParticipantExportJob.objects.exists())

    def test_filters_match_list_before_pagination_and_persist_for_worker(self):
        self.registration.registration_region = " Москва "
        self.registration.save(update_fields=["registration_region"])
        type(self.participant).objects.filter(pk=self.participant.pk).update(
            city="Казань", last_activity=datetime.fromisoformat("2026-10-18T21:00:00+00:00"),
        )
        same_day = create_user(
            password=None, city=" Москва ", email="later-participant@example.invalid",
        )
        tomorrow = create_user(password=None, region="Москва")
        no_activity = create_user(password=None)
        for user, last_activity in (
            (same_day, "2026-10-19T20:59:59.999999+00:00"),
            (tomorrow, "2026-10-19T21:00:00+00:00"),
            (no_activity, None),
        ):
            type(user).objects.filter(pk=user.pk).update(
                last_activity=datetime.fromisoformat(last_activity) if last_activity else None,
            )
            create_program_member(self.program, user=user)
        list_url = reverse("partner_programs:management-participants", args=[self.program.pk])
        query = {
            "region_scope": "selected",
            "region": "Москва",
            "activity": "period",
            "activity_from": "2026-10-19",
            "activity_to": "2026-10-19",
            "order": "activity_desc",
            "limit": 1,
            "offset": 1,
        }
        page = self.api.get(list_url, query)
        self.assertEqual(page.status_code, 200, page.data)
        self.assertEqual(page.data["count"], 2)
        self.assertEqual(page.data["total_count"], 5)
        self.assertEqual(page.data["region_options"], ["Москва"])
        row = page.data["results"][0]
        self.assertEqual((row["email"], row["city"], row["region"]), (
            self.participant.email, "Казань", "Москва",
        ))
        self.assertIsNotNone(row["last_activity"])
        self.assertNotIn("answers", row)

        with patch(DISPATCH_PATH) as dispatch, self.captureOnCommitCallbacks(execute=True):
            response = self.api.post(self.queue_url(), {"query": query}, format="json")
            repeated = self.api.post(self.queue_url(), {"query": {**query, "offset": 0}}, format="json")
            conflict = self.api.post(
                self.queue_url(), {"query": {**query, "order": "activity_asc"}}, format="json",
            )
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(repeated.data["id"], response.data["id"])
        self.assertEqual(conflict.status_code, 409)
        job = ParticipantExportJob.objects.get(pk=response.data["id"])
        dispatch.assert_called_once_with(job.pk)
        self.assertEqual(job.filters, {key: value for key, value in query.items() if key not in ("limit", "offset")})
        self.assertTrue(jobs.process_export_job(job.pk))
        download = self.api.get(self.job_url(job, download=True))
        self.assertEqual(download.status_code, 200)
        sheet = load_workbook(BytesIO(download.content))["Участники"]
        self.assertEqual([row[2:4] for row in list(sheet.values)[1:]], [
            (same_day.email, "Москва"), (self.participant.email, "Москва"),
        ])

    def test_invalid_filters_rejected_on_list_and_queue(self):
        list_url = reverse("partner_programs:management-participants", args=[self.program.pk])
        for query in (
            {"region_scope": "selected"},
            {"region": "Москва"},
            {"activity": "period"},
            {"activity": "period", "activity_from": "invalid"},
            {"activity": "period", "activity_from": "2026-10-20", "activity_to": "2026-10-19"},
            {"activity": "active", "activity_to": "2026-10-19"},
            {"order": "user__email"},
        ):
            with self.subTest(query=query):
                self.assertEqual(self.api.get(list_url, query).status_code, 400)
                self.assertEqual(
                    self.api.post(self.queue_url(), {"query": query}, format="json").status_code, 400,
                )
        self.assertFalse(ParticipantExportJob.objects.exists())

    def test_admin_preview_and_workbook_apply_the_same_filters(self):
        self.registration.registration_region = "Москва"
        self.registration.save(update_fields=["registration_region"])
        client = Client()
        staff = create_user(password=None, is_staff=True, is_superuser=True, is_active=True)
        client.force_login(staff)
        url = reverse("admin:participant_export_page", args=[self.program.pk])
        query = {"region_scope": "selected", "region": "Москва", "order": "activity_asc"}
        page = client.get(url, query)
        self.assertContains(page, self.participant.email)
        self.assertEqual([row.id for row in page.context["page"]], [self.registration.pk])
        with patch(DISPATCH_PATH):
            self.assertRedirects(client.post(url, query), url, fetch_redirect_response=False)
        job = ParticipantExportJob.objects.get(source=jobs.ADMIN_SOURCE, requested_by=staff)
        self.assertEqual(job.filters, query)
        self.assertTrue(jobs.process_export_job(job.pk))
        job.refresh_from_db()
        sheet = load_workbook(BytesIO(bytes(job.content))).worksheets[0]
        self.assertEqual([row[3] for row in list(sheet.values)[1:]], [self.participant.email])

    def test_admin_can_export_selected_participants(self):
        client = Client()
        staff = create_user(password=None, is_staff=True, is_superuser=True, is_active=True)
        client.force_login(staff)
        url = reverse("admin:participant_export_page", args=[self.program.pk])
        self.assertContains(client.get(url), "Выгрузить выбранных")
        selection_url = reverse("admin:participant_export_selection_page", args=[self.program.pk])
        invalid = client.post(selection_url, {"export_mode": "selected"})
        self.assertContains(invalid, "Выберите участников для выгрузки")
        self.assertFalse(ParticipantExportJob.objects.exists())
        with patch(DISPATCH_PATH):
            response = client.post(selection_url, {
                "export_mode": "selected", "participant_id": [self.registration.pk],
            })
        self.assertRedirects(response, url, fetch_redirect_response=False)
        job = ParticipantExportJob.objects.get(source=jobs.ADMIN_SOURCE, requested_by=staff)
        self.assertTrue(jobs.process_export_job(job.pk))
        job.refresh_from_db()
        sheet = load_workbook(BytesIO(bytes(job.content))).worksheets[0]
        self.assertEqual([row[3] for row in list(sheet.values)[1:]], [self.participant.email])

    def test_job_is_private_to_owner_and_scope_and_permission_is_rechecked(self):
        job = self.enqueue()
        self.api.force_authenticate(self.other_manager)
        self.assertEqual(self.api.get(self.job_url(job)).status_code, 404)
        self.assertEqual(self.api.get(self.job_url(job, download=True)).status_code, 404)
        self.assertIsNone(self.api.get(self.queue_url()).data["job"])
        self.api.force_authenticate(self.participant)
        self.assertEqual(self.api.get(self.queue_url()).status_code, 403)
        self.api.force_authenticate(self.manager)
        self.assertEqual(self.api.get(self.queue_url(self.foreign)).status_code, 403)
        self.program.managers.remove(self.manager)
        jobs.process_export_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, jobs.FAILED)
        self.assertIsNone(job.content)
        self.assertEqual(self.api.get(self.job_url(job, download=True)).status_code, 403)

    def test_expired_data_is_unavailable_and_removed(self):
        job = self.enqueue()
        jobs.process_export_job(job.pk)
        ParticipantExportJob.objects.filter(pk=job.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.api.get(self.job_url(job)).data["status"], "expired")
        self.assertEqual(self.api.get(self.job_url(job, download=True)).status_code, 410)
        jobs.delete_expired_exports()
        self.assertEqual(self.api.get(self.job_url(job)).status_code, 404)

    def test_admin_queue_retains_legacy_first_sheet_and_adds_answers(self):
        staff = create_user(password=None, is_staff=True, is_superuser=True, is_active=True)
        client = Client(enforce_csrf_checks=True)
        client.force_login(staff)
        page = reverse("admin:participant_export_page", args=[self.program.pk])
        source = reverse("admin:export_profiles", args=[self.program.pk])
        self.assertContains(client.get(page), "Подготовить Excel")
        self.assertEqual(client.post(page, {"search": ""}).status_code, 403)
        token = client.cookies["csrftoken"].value
        with patch(DISPATCH_PATH) as dispatch, self.captureOnCommitCallbacks(execute=True):
            response = client.post(page, {"search": "", "csrfmiddlewaretoken": token})
        self.assertRedirects(response, page, fetch_redirect_response=False)
        job = ParticipantExportJob.objects.get(source=jobs.ADMIN_SOURCE, requested_by=staff)
        dispatch.assert_called_once_with(job.pk)
        jobs.process_export_job(job.pk)
        self.assertContains(client.get(page), "Скачать Excel")
        link = reverse("admin:participant_export_download", args=[self.program.pk, job.pk])
        response = client.get(link)
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(response.content))
        old_book = load_workbook(BytesIO(client.get(source).content))
        self.assertEqual(book.sheetnames, ["Tablib Dataset", "Анкеты"])
        self.assertEqual(old_book.sheetnames, ["Tablib Dataset"])
        self.assertEqual(book.worksheets[0].freeze_panes, "A2")
        self.assertEqual(list(book.worksheets[0].values), list(old_book.worksheets[0].values))
        self.assertEqual(tuple(next(book.worksheets[0].values))[:5], (
            "Имя", "Фамилия", "Отчество", "Почта", "Дата рождения",
        ))
        values = list(book["Анкеты"].values)
        self.assertIn(("Анна Тестова", self.participant.email, "retired_count", "0"), values)
        self.assertFalse(any("hidden-secret-marker" in str(value) for row in values for value in row))
        self.api.force_authenticate(staff)
        self.assertEqual(self.api.get(self.job_url(job)).status_code, 404)

    def test_legacy_admin_first_sheet_matches_previous_tablib_workbook(self):
        program = create_partner_program(data_schema={"team": {"name": "Название команды"}})
        registration = create_program_member(program, data={"team": "Первая строка\nВторая строка"})
        user = registration.user
        previous = Dataset(headers=["Имя", "Фамилия", "Отчество", "Почта", "Дата рождения", "Название команды"])
        previous.append([
            user.first_name, user.last_name, user.patronymic, user.email, str(user.birthday),
            registration.partner_program_data["team"],
        ])
        expected = load_workbook(BytesIO(previous.export("xlsx"))).active
        staff = create_user(password=None, is_staff=True, is_superuser=True, is_active=True)
        job = ParticipantExportJob.objects.create(
            program=program, requested_by=staff, source=jobs.ADMIN_SOURCE,
            expires_at=timezone.now() + jobs.JOB_LIFETIME,
        )
        self.assertTrue(jobs.process_export_job(job.pk))
        job.refresh_from_db()
        self.assertEqual(job.status, jobs.READY)
        actual = load_workbook(BytesIO(bytes(job.content))).worksheets[0]
        self.assertEqual(actual.title, expected.title)
        self.assertEqual(actual.freeze_panes, expected.freeze_panes)
        self.assertEqual(list(actual.values), list(expected.values))
        self.assertEqual(actual["F1"].font.bold, expected["F1"].font.bold)
        self.assertEqual(actual["F2"].alignment.wrap_text, expected["F2"].alignment.wrap_text)

    def test_admin_without_registration_permission_cannot_download(self):
        client = Client()
        client.force_login(create_user(password=None, is_staff=True, is_active=True))
        self.assertEqual(client.get(reverse("admin:participant_export_page", args=[self.program.pk])).status_code, 403)
        self.assertEqual(client.get(reverse("admin:export_profiles", args=[self.program.pk])).status_code, 403)
