from django.test import TestCase
from django.urls import reverse

from partner_programs.solution_models import ProgramSolution
from partner_programs.tests.helpers import create_partner_program
from partner_programs.tests.solution_test_helpers import create_user
from partner_programs.tests.test_solution_submission import SubmissionFixture


class SolutionReleaseAdminTests(SubmissionFixture, TestCase):
    def setUp(self):
        self.ready()
        self.admin = create_user(is_staff=True, is_superuser=True)
        self.client.force_login(self.admin)

    def action(self, name):
        return reverse("admin:program_solution_management_action", args=(self.program.pk, name))

    def test_scoped_registry_and_form_render(self):
        registry = reverse("admin:program_solution_management", args=(self.program.pk,))
        self.assertContains(self.client.get(registry), self.solution.name)
        self.assertContains(self.client.get(self.action("form")), "Форма решения")
        self.assertContains(self.client.get(self.action("results")), "Результаты решений")
        legacy = create_partner_program()
        legacy_url = reverse("admin:program_solution_management", args=(legacy.pk,))
        self.assertEqual(self.client.get(legacy_url).status_code, 404)

    def test_state_transition_requires_preview_and_rejects_replay(self):
        path = self.action("submit")
        forged = self.client.post(path, {"ids": [self.solution.pk], "stage": "apply", "preview_token": "untrusted"})
        self.assertContains(forged, "заново")
        self.assertEqual(ProgramSolution.objects.get(pk=self.solution.pk).status, "draft")
        checked = self.client.post(path, {"ids": [self.solution.pk], "stage": "preview"})
        self.assertEqual(checked.status_code, 200)
        token = checked.context["preview_token"]
        self.assertTrue(token)
        confirmed = self.client.post(path, {"ids": [self.solution.pk], "stage": "apply", "preview_token": token})
        self.assertEqual(confirmed.status_code, 302)
        saved = ProgramSolution.objects.get(pk=self.solution.pk)
        self.assertEqual(saved.status, "submitted")
        self.assertTrue(saved.submission_snapshot["answers"])
        replay = self.client.post(path, {"ids": [saved.pk], "stage": "apply", "preview_token": token})
        self.assertEqual(replay.status_code, 200)
        saved.refresh_from_db()
        self.assertEqual(saved.status, "submitted")

    def test_django_org_actor_still_needs_membership_or_unscoped_admin_permission(self):
        outsider = create_user(is_staff=True)
        outsider.user_permissions.clear()
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.action("form")).status_code, 404)
        self.program.managers.add(outsider)
        self.assertEqual(self.client.get(self.action("form")).status_code, 200)
