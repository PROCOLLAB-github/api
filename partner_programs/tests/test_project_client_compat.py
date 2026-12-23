"""Project-only clients and cached builds can share the same database."""

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.core.management import get_commands
from django.db import models, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase, override_settings
from django.urls import Resolver404, resolve
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgram
from partner_programs.retired_data import used_by_archived_record
from partner_programs.solution_models import (
    ProgramSolution,
    ProgramSolutionAnswer,
    ProgramSolutionMember,
    SolutionAdministrativeChange,
    SolutionInvitation,
    SolutionRegistrationRemoval,
)
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_program_project,
    create_project,
    create_user,
)


@override_settings(PROGRAM_SOLUTIONS_ENABLED=True)
class ProjectClientCompatibilityTests(TestCase):
    def setUp(self):
        self.program = create_partner_program()
        self.user = create_user(is_active=True)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f"/programs/{self.program.pk}/solution-context/"

    def test_project_context_only_returns_the_callers_link(self):
        create_program_member(self.program, user=self.user)
        project = create_project(leader=self.user)
        link = create_program_project(self.program, project=project)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.data["storage_mode"], "legacy_project")
        self.assertFalse(response.data["can_create"])
        self.assertEqual(
            response.data["current_application"],
            dict(
                kind="legacy_project",
                program_id=self.program.pk,
                project_id=project.pk,
                program_link_id=link.pk,
                name=project.name,
            ),
        )
        self.client.force_authenticate(create_user(is_active=True))
        other = self.client.get(self.url)
        self.assertIsNone(other.data["current_application"])
        self.assertFalse(other.data["is_registered"])
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)
        self.assertEqual(APIClient().get(self.url).status_code, 401)
        self.assertFalse(ProgramSolution.all_objects.exists())

    def test_old_inbox_keeps_pagination_but_has_no_actions(self):
        url = "/solution-invitations/"
        self.assertEqual(APIClient().get(url).status_code, 401)
        inbox = self.client.get(url)
        self.assertEqual(inbox.status_code, 200)
        self.assertEqual(inbox.data, dict(count=0, next=None, previous=None, results=[]))
        self.assertIn("no-store", inbox["Cache-Control"])
        self.assertEqual(self.client.post(url, {}).status_code, 405)
        self.assertEqual(self.client.get(url, {"limit": 999}).status_code, 400)
        self.assertEqual(self.client.get(url, {"program": 1}).status_code, 400)

    def test_no_v2_endpoints_management_command_or_admin(self):
        for suffix in (
            "solutions/",
            "solutions/1/",
            "solutions/1/submit/",
            "published-solutions/",
            "management/solutions/actions/apply/",
            "management/solution-form/",
            "management/solution-results/",
            "management/solution-evaluation/allocation/",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(Resolver404):
                resolve(f"/programs/{self.program.pk}/{suffix}")
        for path in ("/solution-form-templates/", "/solution-invitations/1/accept/"):
            with self.assertRaises(Resolver404):
                resolve(path)
        self.assertNotIn("set_solution_creation", get_commands())
        for model in (
            ProgramSolution,
            ProgramSolutionAnswer,
            ProgramSolutionMember,
            SolutionAdministrativeChange,
            SolutionInvitation,
            SolutionRegistrationRemoval,
        ):
            self.assertFalse(admin.site.is_registered(model))

    def test_archived_program_hidden_from_both_launch_and_cached_context(self):
        self.program.managers.add(self.user)
        self.program.draft = True
        self.program.save(update_fields=["draft"])
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.force_authenticate(create_user(is_active=True))
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_authenticate(self.user)
        PartnerProgram.objects.filter(pk=self.program.pk).update(
            solution_storage_mode="solution"
        )
        for suffix in (
            "",
            "management/launch/",
            "solution-context/",
            "analytics-widget/",
        ):
            self.assertEqual(
                self.client.get(f"/programs/{self.program.pk}/{suffix}").status_code, 404
            )
        with self.assertRaises(ValidationError):
            self.program.save()
        self.assertEqual(
            PartnerProgram._base_manager.get(pk=self.program.pk).solution_storage_mode,
            "solution",
        )

    def test_user_deletion_skips_empty_set_null_but_cannot_clear_archive_actor(self):
        actor = create_user(is_active=True)
        archived = ProgramSolution(
            program=self.program,
            captain=self.user,
            archived_by=actor,
            archived_at=timezone.now(),
            archive_reason="detached",
            archive_snapshot={},
        )
        models.QuerySet(ProgramSolution).bulk_create([archived])
        unrelated = create_user(is_active=True)
        unrelated.delete()
        self.assertIsNone(unrelated.pk)
        actor_id = actor.pk
        with self.assertRaises(ValidationError), transaction.atomic():
            actor.delete()
        archived.refresh_from_db()
        self.assertEqual(archived.archived_by_id, actor_id)

    def test_records_from_prior_release_are_not_writable_or_cascade_deleted(self):
        archived = ProgramSolution(
            program=self.program,
            captain=self.user,
            status="submitted",
            submitted_at=timezone.now(),
            submission_snapshot={"answers": [{"value": {"url": "saved-file"}}]},
        )
        with self.assertRaises(ValidationError):
            archived.save()
        # Seed the old schema directly, outside the read-only application manager.
        models.QuerySet(ProgramSolution).bulk_create([archived])
        self.assertTrue(used_by_archived_record("saved-file"))
        with self.assertRaises(ValidationError):
            ProgramSolution.all_objects.update(name="Изменение")
        with self.assertRaises(ProtectedError), transaction.atomic():
            self.program.delete()
        self.assertEqual(ProgramSolution.all_objects.count(), 1)
