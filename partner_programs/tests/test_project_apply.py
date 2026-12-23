from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue, PartnerProgramProject
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_member,
    create_program_project,
    create_project,
    create_user,
    project_apply_payload,
)
from projects.models import Collaborator, Project


class PartnerProgramProjectApplyAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = create_user(prefix="program-apply-user")
        self.program = create_partner_program()

    def test_member_can_get_project_apply_schema(self):
        create_program_member(self.program, user=self.user)
        field = create_program_field(
            self.program,
            name="track",
            label="Track",
            field_type="select",
            options=["ai", "edu"],
            is_required=True,
        )
        self.client.force_authenticate(self.user)

        response = self.client.get(f"/programs/{self.program.id}/projects/apply/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["program_id"], self.program.id)
        self.assertTrue(response.data["can_submit"])
        self.assertEqual(response.data["program_fields"][0]["id"], field.id)

    def test_non_member_cannot_apply_project(self):
        self.client.force_authenticate(self.user)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            project_apply_payload(),
            format="json",
        )

        self.assertEqual(response.status_code, 403)

    def test_member_can_apply_project_with_program_field_values(self):
        profile = create_program_member(self.program, user=self.user)
        field = create_program_field(
            self.program,
            name="track",
            label="Track",
            field_type="select",
            options=["ai", "edu"],
            is_required=True,
        )
        self.client.force_authenticate(self.user)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            project_apply_payload(
                project={"name": "Program project"},
                program_field_values=[
                    {"field_id": field.id, "value_text": "ai"},
                ],
            ),
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        program_link = PartnerProgramProject.objects.select_related("project").get(
            id=response.data["program_link_id"]
        )
        self.assertEqual(program_link.partner_program, self.program)
        self.assertEqual(program_link.project.leader, self.user)
        self.assertTrue(program_link.project.draft)
        self.assertFalse(program_link.project.is_public)
        self.assertEqual(program_link.project.name, "Program project")
        self.assertTrue(
            PartnerProgramFieldValue.objects.filter(
                program_project=program_link,
                field=field,
                value_text="ai",
            ).exists()
        )
        profile.refresh_from_db()
        self.assertEqual(profile.project, program_link.project)

    def test_manager_can_apply_project_without_program_profile(self):
        manager = create_user(prefix="program-apply-manager")
        self.program.managers.add(manager)
        self.client.force_authenticate(manager)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            project_apply_payload(project={"name": "Manager project"}),
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        program_link = PartnerProgramProject.objects.select_related("project").get(
            id=response.data["program_link_id"]
        )
        self.assertEqual(program_link.project.leader, manager)
        self.assertEqual(program_link.project.name, "Manager project")

    def test_apply_project_rejects_duplicate_project_for_same_leader(self):
        create_program_member(self.program, user=self.user)
        existing_project = create_project(
            leader=self.user,
            name="Existing program project",
        )
        existing_link = create_program_project(
            self.program,
            project=existing_project,
        )
        self.client.force_authenticate(self.user)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            project_apply_payload(project={"name": "Second project"}),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "Проект уже подан в эту программу.")
        self.assertEqual(response.data["project_id"], existing_project.id)
        self.assertEqual(response.data["program_link_id"], existing_link.id)
        self.assertEqual(PartnerProgramProject.objects.count(), 1)

    def test_apply_project_rejects_duplicate_field_values(self):
        create_program_member(self.program, user=self.user)
        field = create_program_field(self.program, name="track")
        self.client.force_authenticate(self.user)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            project_apply_payload(
                program_field_values=[
                    {"field_id": field.id, "value_text": "first"},
                    {"field_id": field.id, "value_text": "second"},
                ],
            ),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(PartnerProgramProject.objects.exists())

    def test_required_answers_are_saved_only_when_provided_and_checked_at_submission(self):
        self.program.is_competitive = True
        self.program.save(update_fields=["is_competitive"])
        create_program_member(self.program, user=self.user)
        fields = [
            create_program_field(
                self.program, name="track", label="Трек", field_type="select",
                options=["AI"], is_required=True,
            ),
            create_program_field(
                self.program, name="website", label="Сайт", field_type="url", is_required=True,
            ),
            create_program_field(
                self.program, name="document", label="Файл", field_type="file", is_required=True,
            ),
        ]
        self.client.force_authenticate(self.user)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            {"project": {"name": "Проект без ответов"}},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        link = PartnerProgramProject.objects.get(pk=response.data["program_link_id"])
        self.assertIsNotNone(link.source_project_id)
        self.assertNotEqual(link.project_id, link.source_project_id)
        self.assertFalse(link.source_project.program_links.exists())
        self.assertFalse(link.field_values.exists())
        detail = self.client.get(f"/programs/{self.program.pk}/").json()
        self.assertEqual(
            detail["current_project_application"],
            {"program_link_id": link.pk, "project_id": link.project_id, "submitted": False},
        )

        base = f"/programs/partner-program-projects/{link.pk}"
        values = ["AI", "https://example.test/website", "https://example.test/file.pdf"]
        for field, value in zip(fields, values):
            rejected = self.client.post(f"{base}/submit/")
            self.assertEqual(rejected.status_code, 400)
            self.assertIn(field.label, rejected.data["detail"])
            saved = self.client.put(
                f"{base}/fields/", [{"field_id": field.pk, "value_text": value}], format="json"
            )
            self.assertEqual(saved.status_code, 200, saved.data)

        detached = self.client.patch(f"/projects/{link.project_id}/", {"partner_program_id": 0})
        self.assertEqual(detached.status_code, 400)
        self.assertEqual(link.field_values.count(), 3)
        self.assertEqual(self.client.post(f"{base}/submit/").status_code, 200)
        link.refresh_from_db()
        self.assertTrue(link.submitted)
        self.assertFalse(link.project.draft)
        self.assertTrue(link.source_project.draft)
        self.assertEqual(
            self.client.patch(f"/projects/{link.project_id}/", {"name": "Замена"}).status_code, 403
        )
        edited = self.client.patch(f"/projects/{link.source_project_id}/", {"name": "Оригинал"})
        self.assertEqual(edited.status_code, 200, edited.data)
        link.project.refresh_from_db()
        self.assertEqual(link.project.name, "Проект без ответов")
        repeated = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            {"project": {"name": "Заявка из второй вкладки"}},
            format="json",
        )
        self.assertEqual(repeated.status_code, 400)
        self.assertTrue(repeated.data["submitted"])
        self.assertEqual(repeated.data["project_id"], link.project_id)
        self.assertEqual(Project.objects.count(), 2)

    def test_solution_mode_refuses_legacy_draft_and_existing_source_paths(self):
        # Simulate a row persisted by an earlier release.
        type(self.program).objects.filter(pk=self.program.pk).update(solution_storage_mode="solution")
        create_program_member(self.program, user=self.user)
        source = create_project(leader=self.user)
        self.client.force_authenticate(self.user)

        draft = self.client.post(
            f"/programs/{self.program.pk}/projects/apply/",
            {"project": {"name": "Черновик"}},
            format="json",
        )
        existing = self.client.post(
            "/projects/assign-to-program/",
            {"project_id": source.pk, "partner_program_id": self.program.pk},
            format="json",
        )
        # A retired program is invisible on both paths, even to a registered user.
        self.assertEqual(draft.status_code, 404)
        self.assertEqual(existing.status_code, 404)
        self.assertFalse(PartnerProgramProject.objects.exists())
        self.assertEqual(Project.objects.count(), 1)

    def test_deleting_original_keeps_copy_protected_and_excludes_it_from_sources(self):
        self.program.is_competitive = True
        self.program.save(update_fields=["is_competitive"])
        create_program_member(self.program, user=self.user)
        field = create_program_field(self.program, name="saved_answer")
        self.client.force_authenticate(self.user)
        created = self.client.post(
            f"/programs/{self.program.pk}/projects/apply/",
            {
                "project": {"name": "Несданная копия"},
                "program_field_values": [{"field_id": field.pk, "value_text": "Ответ"}],
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        copy = PartnerProgramProject.objects.get(pk=created.data["program_link_id"])

        deleted = self.client.delete(f"/projects/{copy.source_project_id}/")
        self.assertEqual(deleted.status_code, 204)
        copy.refresh_from_db()
        self.assertIsNone(copy.source_project_id)
        self.assertTrue(copy.is_application_copy)
        self.assertFalse(copy.submitted)

        choices = self.client.get("/auth/users/projects/?application_sources=true")
        self.assertEqual(choices.status_code, 200)
        self.assertNotIn(copy.project_id, [row["id"] for row in choices.data["results"]])
        other = create_partner_program(is_competitive=True)
        create_program_member(other, user=self.user)
        self.assertEqual(
            self.client.post(
                "/projects/assign-to-program/",
                {"project_id": copy.project_id, "partner_program_id": other.pk},
                format="json",
            ).status_code,
            400,
        )
        for program_id in (0, other.pk):
            with self.subTest(program_id=program_id):
                reply = self.client.patch(
                    f"/projects/{copy.project_id}/",
                    {"partner_program_id": program_id},
                    format="json",
                )
                self.assertEqual(reply.status_code, 400)
                self.assertEqual(copy.field_values.get().value_text, "Ответ")
        self.assertEqual(copy.project.program_links.get().partner_program_id, self.program.pk)

    def test_apply_project_rejects_field_from_another_program(self):
        create_program_member(self.program, user=self.user)
        other_program = create_partner_program(name="Other program")
        other_field = create_program_field(other_program, name="foreign_field")
        self.client.force_authenticate(self.user)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            project_apply_payload(
                program_field_values=[
                    {"field_id": other_field.id, "value_text": "foreign"},
                ],
            ),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(PartnerProgramProject.objects.exists())

    def test_apply_project_is_blocked_after_submission_deadline(self):
        self.program.datetime_project_submission_ends = (
            timezone.now() - timezone.timedelta(days=1)
        )
        self.program.save(update_fields=["datetime_project_submission_ends"])
        create_program_member(self.program, user=self.user)
        self.client.force_authenticate(self.user)

        response = self.client.post(
            f"/programs/{self.program.id}/projects/apply/",
            project_apply_payload(),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data[0],
            "Срок подачи проектов в программу завершён.",
        )


class ParallelProjectApplicationTests(TransactionTestCase):
    def test_assign_and_create_in_two_tabs_produce_one_competitive_copy(self):
        if connection.vendor != "postgresql":
            self.skipTest("Проверка блокировок PostgreSQL.")
        leader = create_user()
        program = create_partner_program(is_competitive=True)
        create_program_member(program, user=leader)
        source = create_project(leader=leader)
        ready = Barrier(2, timeout=15)

        def post(url, data):
            close_old_connections()
            try:
                client = APIClient()
                client.force_authenticate(leader)
                ready.wait()
                return client.post(url, data, format="json")
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            assign = executor.submit(
                post,
                "/projects/assign-to-program/",
                {"project_id": source.pk, "partner_program_id": program.pk},
            )
            apply = executor.submit(
                post, f"/programs/{program.pk}/projects/apply/", {"project": {"name": "Новый"}}
            )
            responses = [assign.result(timeout=30), apply.result(timeout=30)]
        self.assertIn([response.status_code for response in responses], [[201, 400], [200, 201]])
        link = program.program_projects.get()
        self.assertEqual([response.data["program_link_id"] for response in responses], [link.pk] * 2)
        self.assertIsNotNone(link.source_project_id)
        self.assertEqual(Collaborator.objects.filter(project=link.project, user=leader).count(), 1)
