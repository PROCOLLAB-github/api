from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from partner_programs.tests.test_case_fields import create_case_field
from project_rates.models import (
    ExpertCaseScope,
    ExpertInvitation,
    ProjectExpertAssignment,
)
from project_rates.models import ProjectScore
from project_rates.tasks import send_expert_invitation
from project_rates.tests.helpers import (
    create_rate_criteria,
    create_rate_expert,
    create_rate_program,
    create_rate_project,
    create_rate_user,
    link_project_to_program,
)
from project_rates.workspace import digest
from projects.models import Collaborator
from users.models import CustomUser


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EXPERT_WORKSPACE_FRONTEND_URL="https://app.procollab.ru",
)
class ProductionEvaluationWorkspaceTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.program = create_rate_program(is_competitive=True, max_project_rates=None)
        self.manager = create_rate_user(prefix="workspace-manager")
        self.program.managers.add(self.manager)
        self.expert = create_rate_expert(program=self.program)
        self.project = create_rate_project()
        self.link = link_project_to_program(self.program, self.project)
        self.link.submitted = True
        self.link.save(update_fields=["submitted"])
        self.management = f"/programs/{self.program.pk}/management/"
        self.client.force_authenticate(self.manager)

    def workspace(self):
        response = self.client.get(self.management + "experts/")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def assign(self, expert_ids, *, project_ids=None, mode="add", revision=None):
        return self.client.post(
            self.management + "project-experts/",
            {
                "revision": revision or self.workspace()["revision"],
                "project_ids": [self.project.pk] if project_ids is None else project_ids,
                "expert_ids": expert_ids,
                "mode": mode,
            },
            format="json",
        )

    def test_assignment_uses_configured_limit_without_switching_legacy_mode(self):
        second = create_rate_expert(program=self.program)
        third = create_rate_expert(program=self.program)
        criteria = create_rate_criteria(self.program)
        ProjectScore.objects.create(
            criteria=criteria, project=self.project, user=third, value="7"
        )
        revision = self.workspace()["revision"]
        picked = [self.expert.expert.pk, second.expert.pk]
        response = self.assign(picked, revision=revision)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.program.project_expert_assignments.count(), 2)
        self.program.refresh_from_db()
        self.assertFalse(self.program.is_distributed_evaluation)
        self.assertIsNone(self.program.required_evaluators)
        self.assertEqual(self.assign(picked, revision=revision).status_code, 409)

        self.program.max_project_rates = 2
        self.program.save(update_fields=["max_project_rates"])
        response = self.assign([third.expert.pk])
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data["code"], "expert_limit_reached")

        ProjectScore.objects.create(
            criteria=criteria, project=self.project, user=self.expert, value="8"
        )
        response = self.assign([second.expert.pk], mode="replace")
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data["code"], "scores_protected")
        self.assertEqual(self.program.project_expert_assignments.count(), 2)
        self.program.is_distributed_evaluation = True
        self.program.save(update_fields=["is_distributed_evaluation"])
        response = self.assign([self.expert.expert.pk], mode="replace")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.program.project_expert_assignments.count(), 1)
        self.program.refresh_from_db()
        self.assertTrue(self.program.is_distributed_evaluation)
        self.assertIsNone(self.program.required_evaluators)
        self.assertEqual(ProjectScore.objects.filter(criteria=criteria).count(), 2)

    def test_assignment_rejects_foreign_unsent_draft_and_own_team(self):
        outsider = create_rate_expert(program=create_rate_program())
        inactive = create_rate_expert(program=self.program)
        CustomUser.objects.filter(pk=inactive.pk).update(is_active=False)
        self.assertEqual(self.assign([outsider.expert.pk]).status_code, 400)
        self.assertEqual(self.assign([inactive.expert.pk]).status_code, 400)

        wrong_project = create_rate_project()
        link_project_to_program(create_rate_program(), wrong_project)
        self.assertEqual(
            self.assign(
                [self.expert.expert.pk], project_ids=[wrong_project.pk]
            ).status_code,
            400,
        )
        self.link.submitted = False
        self.link.save(update_fields=["submitted"])
        self.assertEqual(self.assign([self.expert.expert.pk]).status_code, 400)
        self.link.submitted = True
        self.link.save(update_fields=["submitted"])
        self.project.draft = True
        self.project.save(update_fields=["draft"])
        self.assertEqual(self.assign([self.expert.expert.pk]).status_code, 400)
        self.project.draft = False
        self.project.save(update_fields=["draft"])

        Collaborator.objects.bulk_create(
            [Collaborator(project=self.project, user=self.expert)]
        )
        self.assertEqual(self.assign([self.expert.expert.pk]).status_code, 400)
        self.assertFalse(ProjectExpertAssignment.objects.exists())
        self.client.force_authenticate(outsider)
        response = self.client.get(self.management + "experts/")
        self.assertIn(response.status_code, (403, 404))

    def test_invite_resend_revoke_and_accept_without_changing_user_type(self):
        create_case_field(self.program)
        invited = create_rate_user(prefix="workspace-invited")
        with patch(
            "project_rates.tasks.send_expert_invitation.delay", send_expert_invitation.run
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    self.management + "experts/", {"email": invited.email}, format="json"
                )
            self.assertEqual(response.status_code, 201, response.data)
            self.assertTrue(response.data["all_cases"])
            invitation = ExpertInvitation.objects.get(pk=response.data["id"])
            token = mail.outbox[0].body.split("/expert-invitation/")[1].split()[0]
            self.assertEqual(digest(token), invitation.token_digest)
            self.assertEqual(invitation.delivery_status, "sent")
            self.assertNotIn(token, str(response.data))
            self.assertIn(
                "https://app.procollab.ru/expert-invitation/", mail.outbox[0].body
            )
            action = self.management + f"expert-invitations/{invitation.pk}/"
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(action + "resend/").status_code, 200)

        old_url = f"/evaluation/invitations/{token}/"
        self.assertEqual(self.client.get(old_url).status_code, 404)
        new_token = mail.outbox[1].body.split("/expert-invitation/")[1].split()[0]
        public_url = f"/evaluation/invitations/{new_token}/"
        self.assertEqual(self.client.post(public_url + "accept/").status_code, 403)
        self.client.force_authenticate(invited)
        response = self.client.get(public_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertTrue(response.data["matches_account"])
        own_url = f"/evaluation/own-invitations/{invitation.pk}/accept/"
        self.assertEqual(self.client.post(own_url).status_code, 200)
        self.assertEqual(self.client.post(public_url + "accept/").status_code, 200)
        invited.refresh_from_db()
        self.assertEqual(invited.user_type, CustomUser.MEMBER)
        self.assertTrue(invited.expert.programs.filter(pk=self.program.pk).exists())
        self.assertTrue(ExpertCaseScope.objects.get(expert=invited.expert).all_cases)
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.client.post(action + "revoke/").status_code, 409)
        self.program.refresh_from_db()
        self.assertFalse(self.program.is_distributed_evaluation)
        self.assertIsNone(self.program.required_evaluators)

        with patch(
            "project_rates.tasks.send_expert_invitation.delay", send_expert_invitation.run
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    self.management + "experts/",
                    {"email": "revoked-expert@example.com"},
                    format="json",
                )
        self.assertEqual(response.status_code, 201, response.data)
        revoked_token = mail.outbox[2].body.split("/expert-invitation/")[1].split()[0]
        revoked_url = (
            self.management + f"expert-invitations/{response.data['id']}/revoke/"
        )
        self.assertEqual(self.client.post(revoked_url).status_code, 204)
        self.assertEqual(
            self.client.get(f"/evaluation/invitations/{revoked_token}/").status_code,
            410,
        )

    def test_public_registration_grants_expert_role_and_uses_token_once(self):
        create_case_field(self.program)
        with patch("project_rates.tasks.send_expert_invitation.delay") as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    self.management + "experts/",
                    {
                        "email": "workspace-register@example.com",
                        "all_cases": False,
                        "case_names": ["A"],
                    },
                    format="json",
                )
        self.assertEqual(response.status_code, 201, response.data)
        _, token = enqueue.call_args.args
        self.client.force_authenticate(None)
        registration = {
            "first_name": "Елена",
            "last_name": "Петрова",
            "password": "unrelatedX7-phrase",
            "repeat_password": "unrelatedX7-phrase",
            "accept_policy": True,
            "accept_age": True,
        }
        url = f"/evaluation/invitations/{token}/register/"
        response = self.client.post(url, registration, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.assertNotIn(token, str(response.data))
        user = CustomUser.objects.get(email="workspace-register@example.com")
        self.assertEqual(user.user_type, CustomUser.EXPERT)
        self.assertTrue(user.is_active)
        self.assertIsNone(user.birthday)
        scope = ExpertCaseScope.objects.get(
            expert=user.expert, partner_program=self.program
        )
        self.assertFalse(scope.all_cases)
        self.assertEqual(scope.case_names, ["A"])
        self.assertEqual(
            self.client.post(url, registration, format="json").status_code, 410
        )
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.assign([user.expert.pk]).status_code, 400)

    def test_cabinet_is_scoped_and_completion_uses_non_text_criteria(self):
        other = create_rate_expert(program=self.program)
        required = create_rate_criteria(self.program)
        create_rate_criteria(self.program, name="Comment", type="str")
        response = self.assign([self.expert.expert.pk, other.expert.pk])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.client.get("/evaluation/programs/").data["results"], [])

        score = ProjectScore.objects.create(
            criteria=required, project=self.project, user=self.expert, value="0.5"
        )
        self.assertEqual(self.workspace()["ready_projects"], 0)
        self.client.force_authenticate(self.expert)
        pending = self.client.get("/evaluation/programs/?include=projects&status=pending")
        self.assertEqual(pending.status_code, 200, pending.data)
        self.assertEqual(pending.data["results"][0]["completed"], 0)
        self.assertEqual(
            pending.data["projects"]["results"][0]["project_id"], self.project.pk
        )

        score.value = "8"
        score.save(update_fields=["value"])
        self.client.force_authenticate(self.manager)
        organizer_workspace = self.workspace()
        expert_row = next(
            row
            for row in organizer_workspace["experts"]
            if row["id"] == self.expert.expert.pk
        )
        self.assertEqual(expert_row["completed"], 1)
        assignment = next(
            row
            for row in organizer_workspace["projects"][0]["experts"]
            if row["expert_id"] == self.expert.expert.pk
        )
        self.assertTrue(assignment["completed"])
        self.assertEqual(organizer_workspace["ready_projects"], 1)
        self.client.force_authenticate(self.expert)
        response = self.client.get(
            "/evaluation/programs/?include=projects&status=completed"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["results"][0]["completed"], 1)
        self.assertEqual(response.data["projects"]["count"], 1)
        score_project = response.data["projects"]["results"][0]
        self.assertEqual(score_project["project_id"], self.project.pk)
        own = ProjectExpertAssignment.objects.get(expert=self.expert.expert)
        self.assertEqual(score_project["assignment_id"], own.pk)

        self.expert.expert.programs.remove(self.program)
        data = self.client.get("/evaluation/programs/?include=projects").data
        self.assertFalse(data["has_access"])
        self.assertEqual(data["projects"]["results"], [])

    def test_non_competitive_program_evaluates_projects_without_submission(self):
        self.program.is_competitive = False
        self.program.save(update_fields=["is_competitive"])
        self.link.submitted = False
        self.link.save(update_fields=["submitted"])
        criterion = create_rate_criteria(self.program)
        self.assertEqual(self.workspace()["projects"][0]["id"], self.project.pk)
        response = self.assign([self.expert.expert.pk])
        self.assertEqual(response.status_code, 200, response.data)

        self.client.force_authenticate(self.expert)
        response = self.client.get(
            "/evaluation/programs/?include=projects&status=pending"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["projects"]["results"][0]["can_rate"])
        ProjectScore.objects.create(
            criteria=criterion, project=self.project, user=self.expert, value="8"
        )
        response = self.client.get(
            "/evaluation/programs/?include=projects&status=completed"
        )
        self.assertEqual(response.data["projects"]["count"], 1)
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.workspace()["ready_projects"], 1)
