from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.tests.test_case_fields import create_case_field
from project_rates.models import ExpertCaseScope, ExpertInvitation, ProjectScore
from project_rates.tests.helpers import (
    create_rate_criteria,
    create_rate_expert,
    create_rate_program,
    create_rate_project,
    create_rate_user,
    link_project_to_program,
)


class ExpertRosterTests(TestCase):
    def setUp(self):
        self.program = create_rate_program(is_competitive=True, max_project_rates=2)
        self.field = create_case_field(self.program)
        self.manager = create_rate_user(prefix="roster-manager")
        self.manager.is_staff = True
        self.manager.save(update_fields=["is_staff"])
        self.program.managers.add(self.manager)
        self.expert = create_rate_expert(program=self.program)
        self.expert_id = self.expert.expert.pk
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.management = f"/programs/{self.program.pk}/management/"

    def add_project(self, case_name=None):
        project = create_rate_project()
        link = link_project_to_program(self.program, project)
        if case_name is not None:
            PartnerProgramFieldValue.objects.create(
                program_project=link, field=self.field, value_text=case_name
            )
        link.submitted = True
        link.save(update_fields=["submitted"])
        return project

    def revision(self):
        response = self.api.get(self.management + "experts/")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["revision"]

    def set_scope(self, case_names, *, expert_id=None, revision=None):
        expert_id = self.expert_id if expert_id is None else expert_id
        return self.api.put(
            self.management + f"experts/{expert_id}/cases/",
            {
                "revision": self.revision() if revision is None else revision,
                "all_cases": False,
                "case_names": case_names,
            },
            format="json",
        )

    def bulk(self, action, *, revision=None, **data):
        return self.api.post(
            self.management + "experts/bulk/",
            {
                "revision": self.revision() if revision is None else revision,
                "action": action,
                **data,
            },
            format="json",
        )

    def assign(self, project_id, revision):
        return self.api.post(
            self.management + "project-experts/",
            {
                "revision": revision,
                "project_ids": [project_id],
                "expert_ids": [self.expert_id],
                "mode": "add",
            },
            format="json",
        )

    def invite(self, email):
        response = self.api.post(
            self.management + "experts/", {"email": email}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        return ExpertInvitation.objects.get(pk=response.data["id"])

    def test_scope_applies_to_new_assignments_and_keeps_saved_score_and_old_plan_stale(
        self,
    ):
        historical = self.add_project("B")
        outside = self.add_project("C")
        compatible = self.add_project("A")
        no_case = self.add_project()
        self.assertEqual(self.assign(historical.pk, self.revision()).status_code, 200)
        score = ProjectScore.objects.create(
            criteria=create_rate_criteria(self.program),
            project=historical,
            user=self.expert,
            value="1",
        )
        revision = self.revision()
        old_preview = self.api.post(
            self.management + "expert-allocation/",
            {"expert_ids": [self.expert_id], "revision": revision},
            format="json",
        )
        self.assertEqual(old_preview.status_code, 200, old_preview.data)
        response = self.set_scope(["A", None], revision=revision)
        self.assertEqual(response.status_code, 200, response.data)
        updated_revision = response.data["revision"]
        self.assertNotEqual(updated_revision, revision)
        self.assertEqual(response.data["experts"][0]["case_names"], ["A", None])
        self.assertEqual(self.set_scope(["B"], revision=revision).status_code, 409)
        self.assertEqual(self.assign(outside.pk, updated_revision).status_code, 400)
        self.assertEqual(self.assign(historical.pk, updated_revision).status_code, 200)
        stale_apply = self.api.post(
            self.management + "expert-allocation/apply/",
            {"plan_token": old_preview.data["plan_token"]},
            format="json",
        )
        self.assertEqual(stale_apply.status_code, 409, stale_apply.data)
        preview = self.api.post(
            self.management + "expert-allocation/",
            {"expert_ids": [self.expert_id], "revision": updated_revision},
            format="json",
        )
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(
            {row["project_id"] for row in preview.data["assignments"]},
            {compatible.pk, no_case.pk},
        )
        self.assertEqual(self.assign(no_case.pk, updated_revision).status_code, 200)
        score.refresh_from_db()
        self.assertEqual(score.value, "1")
        self.program.refresh_from_db()
        self.assertFalse(self.program.is_distributed_evaluation)
        self.assertIsNone(self.program.required_evaluators)

    def test_scope_rejects_foreign_empty_and_unauthorized_writes(self):
        outsider = create_rate_expert(program=create_rate_program())
        self.assertEqual(
            self.set_scope(["A"], expert_id=outsider.expert.pk).status_code, 404
        )
        self.assertEqual(
            self.bulk(
                "cases",
                expert_ids=[self.expert_id, outsider.expert.pk],
                all_cases=False,
                case_names=["A"],
            ).status_code,
            400,
        )
        self.assertEqual(self.set_scope(["Другая программа"]).status_code, 400)
        self.assertEqual(self.set_scope([]).status_code, 400)
        revision = self.revision()
        self.api.force_authenticate(outsider)
        self.assertEqual(self.set_scope(["A"], revision=revision).status_code, 403)
        self.assertFalse(ExpertCaseScope.objects.exists())

    def test_bulk_scope_updates_mixed_rows_and_resend_retry_uses_revision(self):
        invited_user = create_rate_user(prefix="roster-invited")
        first = self.invite(invited_user.email)
        second = self.invite("second@example.com")
        response = self.bulk(
            "cases",
            expert_ids=[self.expert_id, self.expert_id],
            invitation_ids=[first.pk, second.pk],
            all_cases=False,
            case_names=["B", "B"],
        )
        self.assertEqual(response.status_code, 200, response.data)
        scope = ExpertCaseScope.objects.get(
            expert_id=self.expert_id, partner_program=self.program
        )
        self.assertEqual(scope.case_names, ["B"])
        first.refresh_from_db()
        self.assertEqual(first.case_names, ["B"])

        revision = response.data["revision"]
        with patch("project_rates.tasks.send_expert_invitation.delay") as send:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.bulk(
                    "resend", revision=revision, invitation_ids=[first.pk, second.pk]
                )
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(send.call_count, 2)
            with self.captureOnCommitCallbacks(execute=True):
                replay = self.bulk(
                    "resend", revision=revision, invitation_ids=[first.pk, second.pk]
                )
            self.assertEqual(replay.status_code, 409, replay.data)
            self.assertEqual(send.call_count, 2)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.case_names, ["B"])
        self.assertEqual(second.case_names, ["B"])

        self.api.force_authenticate(invited_user)
        accepted = self.api.post(f"/evaluation/own-invitations/{first.pk}/accept/")
        self.assertEqual(accepted.status_code, 200, accepted.data)
        joined_scope = ExpertCaseScope.objects.get(
            expert__user=invited_user, partner_program=self.program
        )
        self.assertFalse(joined_scope.all_cases)
        self.assertEqual(joined_scope.case_names, ["B"])
        self.api.force_authenticate(self.manager)
        self.assertEqual(
            self.bulk("revoke", invitation_ids=[first.pk, second.pk]).status_code,
            409,
        )
        second.refresh_from_db()
        self.assertEqual(second.status, "pending")
        revoked = self.bulk("revoke", invitation_ids=[second.pk, second.pk])
        self.assertEqual(revoked.status_code, 200, revoked.data)
        second.refresh_from_db()
        self.assertEqual(second.status, "revoked")

    def test_admin_shares_scope_validation_and_bulk_revision(self):
        invitation = self.invite("admin-guest@example.com")
        url = reverse("admin:program_evaluation_experts", args=[self.program.pk])
        self.client.force_login(self.manager)
        page = self.client.get(url)
        self.assertContains(page, "Выбранные кейсы")
        self.assertContains(page, "Отозвать выбранные приглашения")
        revision = self.revision()
        form = {
            "action": "bulk-cases",
            "revision": revision,
            "selected_expert": [self.expert_id],
            "selected_invitation": [invitation.pk],
            "scope": "selected",
            "case": ["case:A", "without_case"],
        }
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertEqual(self.client.post(url, form).status_code, 409)
        self.assertEqual(
            ExpertCaseScope.objects.get(expert_id=self.expert_id).case_names, ["A", None]
        )
        invitation.refresh_from_db()
        self.assertEqual(invitation.case_names, ["A", None])
        invalid = self.client.post(
            url,
            {
                "action": "invitation-cases",
                "revision": self.revision(),
                "invitation_id": invitation.pk,
                "scope": "selected",
                "case": ["case:Чужой кейс"],
            },
        )
        self.assertContains(invalid, "Выберите кейсы этой программы.", status_code=400)
        updated = self.api.post(
            self.management + f"expert-invitations/{invitation.pk}/cases/",
            {"revision": self.revision(), "all_cases": True, "case_names": []},
            format="json",
        )
        self.assertEqual(updated.status_code, 200, updated.data)
        invitation.refresh_from_db()
        self.assertTrue(invitation.all_cases)
        self.assertEqual(invitation.case_names, [])
        revoke_payload = {
            "selected_invitation": [invitation.pk],
            "revision": self.revision(),
        }
        preview = self.client.post(
            url, {"action": "preview-bulk-revoke", **revoke_payload}
        )
        self.assertContains(preview, "Подтвердить отзыв")
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "pending")
        applied = self.client.post(url, {"action": "bulk-revoke", **revoke_payload})
        self.assertEqual(applied.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "revoked")

    def test_api_and_admin_export_the_same_filtered_roster(self):
        invitation = self.invite("selected-export@example.com")
        self.invite("other-export@example.com")
        self.client.force_login(self.manager)
        url = reverse("admin:program_evaluation_experts", args=[self.program.pk])
        filters = {"q": " SELECTED-EXPORT ", "status": "pending"}
        api = self.api.get(self.management + "experts/export/", filters)
        admin = self.client.get(url, {"action": "export", **filters})
        for response in (api, admin):
            self.assertEqual(response.status_code, 200)
            self.assertIn(
                f"program-{self.program.pk}-experts.xlsx", response["Content-Disposition"]
            )
            book = load_workbook(BytesIO(response.content), read_only=True)
            rows = list(book["Эксперты"].values)
            book.close()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0][2], "Почта")
            self.assertEqual(rows[1][2], invitation.email)
            self.assertEqual(rows[1][3], "Все кейсы")
            self.assertEqual(rows[1][4], "Ожидает принятия")
            self.assertIn("no-store", response["Cache-Control"])

        outsider = create_rate_user(prefix="roster-export-outsider")
        self.api.force_authenticate(outsider)
        self.assertEqual(
            self.api.get(self.management + "experts/export/").status_code, 403
        )
