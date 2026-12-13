"""Public routing metadata does not grant access to the program's private content."""

from django.test import TestCase
from rest_framework.test import APIClient

from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
)
from partner_programs.tests.solution_test_helpers import create_user
from project_rates.tests.helpers import create_rate_expert


class SolutionProgramRoutingTests(TestCase):
    def test_mode_is_explicit_for_member_expert_and_outsider_without_private_fields(self):
        client = APIClient()
        for mode in ("legacy_project", "solution"):
            program = create_partner_program(
                solution_storage_mode=mode, description="Закрытое описание"
            )
            member = create_user()
            create_program_member(program, user=member)
            expert = create_rate_expert(program=program)
            outsider = create_user()
            for user in (member, expert, outsider):
                with self.subTest(mode=mode, user=user.pk):
                    client.force_authenticate(user)
                    response = client.get(f"/programs/{program.pk}/")
                    self.assertEqual(response.status_code, 200, response.data)
                    if mode == "solution":
                        self.assertEqual(response.data["solution_storage_mode"], mode)
                    else:
                        self.assertNotIn("solution_storage_mode", response.data)
                    self.assertNotIn("solutions", response.data)
                    self.assertNotIn("submission_snapshot", response.data)
                    if user != member:
                        self.assertNotIn("description", response.data)
                        self.assertNotIn("links", response.data)

    def test_routing_metadata_cannot_be_changed_via_public_detail(self):
        program = create_partner_program(solution_storage_mode="solution")
        member = create_user()
        create_program_member(program, user=member)
        client = APIClient()
        client.force_authenticate(member)

        response = client.patch(
            f"/programs/{program.pk}/", {"solution_storage_mode": "legacy_project"}, format="json"
        )

        self.assertEqual(response.status_code, 405, response.data)
        program.refresh_from_db()
        self.assertEqual(program.solution_storage_mode, "solution")
