from urllib.parse import urlencode

from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from invites.models import Invite
from partner_programs.models import (
    PartnerProgramFieldValue,
    PartnerProgramProject,
    PartnerProgramUserProfile,
)
from partner_programs.participant_removal_admin import LIST_URL, REMOVAL_URL
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_member,
    create_program_project,
    create_project,
    create_user,
)
from project_rates.models import ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import create_rate_criteria, create_rate_expert
from projects.models import Collaborator


class ProgramParticipantRemovalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True, is_staff=True)
        cls.manager.groups.add(Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)[0])
        cls.manager.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="partner_programs",
                codename="view_partnerprogramuserprofile",
            )
        )
        cls.outside = create_user(is_active=True, is_staff=True)
        cls.outside.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="partner_programs",
                codename="view_partnerprogramuserprofile",
            )
        )
        cls.program = create_partner_program(is_competitive=True, required_evaluators=1)
        cls.program.managers.add(cls.manager)
        cls.other_program = create_partner_program(is_competitive=True, required_evaluators=1)
        cls.leader = create_user(first_name="Лидер")
        cls.member = create_user(first_name="Участник")
        cls.led = create_program_project(
            cls.program,
            project=create_project(leader=cls.leader, name="Проект лидера"),
            submitted=True,
        )
        cls.other_link = create_program_project(
            cls.other_program, project=cls.led.project, submitted=True
        )
        cls.team = create_program_project(
            cls.program, project=create_project(name="Проект команды"), submitted=True
        )
        cls.leader_profile = create_program_member(
            cls.program, user=cls.leader, project=cls.led.project, data={"answer": "Удаляется"}
        )
        cls.member_profile = create_program_member(
            cls.program, user=cls.member, project=cls.team.project, data={"answer": "Удаляется"}
        )
        cls.staying = create_program_member(
            cls.program, project=cls.led.project, data={"old": "Сохранится"}
        )
        cls.other_profile = create_program_member(
            cls.other_program,
            user=cls.leader,
            project=cls.led.project,
            data={"old": "Другой ответ"},
        )
        cls.member_row = Collaborator.objects.create(project=cls.team.project, user=cls.member)
        cls.invite = Invite.objects.create(
            project=cls.team.project, user=cls.member, is_accepted=True
        )
        cls.unrelated_invite = Invite.objects.create(project=cls.led.project, user=cls.member)
        own_field = create_program_field(cls.program)
        foreign_field = create_program_field(cls.other_program)
        cls.field_value, cls.other_field_value = PartnerProgramFieldValue.objects.bulk_create(
            [
                PartnerProgramFieldValue(
                    program_project=cls.led, field=own_field, value_text="К удалению"
                ),
                PartnerProgramFieldValue(
                    program_project=cls.other_link, field=foreign_field, value_text="Сохранится"
                ),
            ]
        )
        cls.expert = create_rate_expert(program=cls.program)
        cls.expert.expert.programs.add(cls.other_program)
        criterion = create_rate_criteria(cls.program, min_value=0, max_value=10)
        other_criterion = create_rate_criteria(cls.other_program, min_value=0, max_value=10)
        for link, goal, value in (
            (cls.led, criterion, "8"),
            (cls.team, criterion, "6"),
            (cls.other_link, other_criterion, "3"),
        ):
            ProjectExpertAssignment.objects.create(
                project=link.project, partner_program=link.partner_program, expert=cls.expert.expert
            )
            ProjectScore.objects.create(
                project=link.project, criteria=goal, user=cls.expert, value=value
            )

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.ids = [self.leader_profile.pk, self.member_profile.pk]
        self.base = f"/programs/{self.program.pk}/management/participants/removal/"

    def get_preview(self, ids=None):
        response = self.api.post(
            self.base + "preview/",
            {"registration_ids": self.ids if ids is None else ids},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        return response.json()

    def apply(self, token, ids=None):
        return self.api.post(
            self.base + "apply/",
            {"registration_ids": self.ids if ids is None else ids, "preview_token": token},
            format="json",
        )

    def rating(self):
        response = self.api.get(f"/programs/{self.program.pk}/management/results/")
        self.assertEqual(response.status_code, 200, response.data)
        return {
            row["name"]: row["place"]
            for group in response.data["groups"]
            for row in group["projects"]
        }

    def test_bulk_removal_changes_only_the_previewed_registrations_and_related_data(self):
        score_rows = list(ProjectScore.objects.order_by("pk").values())
        self.assertEqual(self.rating(), {"Проект лидера": 1, "Проект команды": 2})
        impact = self.get_preview(list(reversed(self.ids)))
        self.assertEqual(impact["participant_count"], 2)
        self.assertEqual(
            impact["projects"],
            [{"name": "Проект лидера", "in_ranking": True, "field_value_count": 1}],
        )
        self.assertEqual(
            impact["team_changes"],
            [
                {
                    "name": "Проект команды",
                    "members_count": 1,
                    "invitations_count": 1,
                    "submitted": True,
                    "members": [
                        next(p for p in impact["participants"] if p["id"] == self.member_profile.pk)
                    ],
                }
            ],
        )
        self.assertEqual(impact["removed_assignments_count"], 1)
        self.assertEqual(impact["score_count"], 1)
        self.assertTrue(
            PartnerProgramUserProfile.objects.filter(pk=self.leader_profile.pk).exists()
        )
        self.assertTrue(Invite.objects.filter(pk=self.invite.pk).exists())
        result = self.apply(impact["preview_token"])
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.json(), {"removed": 2})

        self.assertFalse(PartnerProgramUserProfile.objects.filter(pk__in=self.ids).exists())
        self.member.refresh_from_db()
        self.leader.refresh_from_db()
        self.led.project.refresh_from_db()
        self.team.refresh_from_db()
        self.other_link.refresh_from_db()
        self.other_field_value.refresh_from_db()
        self.unrelated_invite.refresh_from_db()
        self.other_profile.refresh_from_db()
        self.assertEqual(self.other_profile.partner_program_data, {"old": "Другой ответ"})
        self.assertEqual(self.other_profile.project_id, self.led.project_id)
        self.staying.refresh_from_db()
        self.assertEqual(self.staying.partner_program_data, {"old": "Сохранится"})
        self.assertIsNone(self.staying.project_id)
        self.assertFalse(PartnerProgramProject.objects.filter(pk=self.led.pk).exists())
        self.assertFalse(PartnerProgramFieldValue.objects.filter(pk=self.field_value.pk).exists())
        self.assertFalse(Collaborator.objects.filter(pk=self.member_row.pk).exists())
        self.assertFalse(Invite.objects.filter(pk=self.invite.pk).exists())
        self.assertEqual(self.program.project_expert_assignments.count(), 1)
        self.assertEqual(self.other_program.project_expert_assignments.count(), 1)
        self.assertEqual(list(ProjectScore.objects.order_by("pk").values()), score_rows)
        self.assertEqual(self.rating(), {"Проект команды": 1})
        self.assertEqual(self.apply(impact["preview_token"]).status_code, 409)

    def test_shared_nonleader_team_blocks_the_whole_selection(self):
        token = self.get_preview()["preview_token"]
        create_program_project(self.other_program, project=self.team.project)
        response = self.api.post(
            self.base + "preview/", {"registration_ids": self.ids}, format="json"
        )
        self.assertEqual(response.status_code, 409, response.data)
        self.assertIn("общая для нескольких программ", response.data["detail"])
        self.assertEqual(self.apply(token).status_code, 409)
        self.assertEqual(PartnerProgramUserProfile.objects.filter(pk__in=self.ids).count(), 2)
        self.assertTrue(Collaborator.objects.filter(pk=self.member_row.pk).exists())

    def test_preview_is_bound_to_registration_ids_program_and_actor(self):
        token = self.get_preview()["preview_token"]
        self.assertEqual(self.apply(token, [self.ids[0]]).status_code, 409)
        for ids, status in (
            ([self.other_profile.pk], 409),
            ([self.ids[0], self.ids[0]], 400),
            ([], 400),
            (list(range(1, 502)), 400),
        ):
            response = self.api.post(
                self.base + "preview/", {"registration_ids": ids}, format="json"
            )
            self.assertEqual(response.status_code, status, response.data)
        self.program.managers.add(self.outside)
        self.api.force_authenticate(self.outside)
        self.assertEqual(self.apply(token).status_code, 409)
        self.program.managers.remove(self.outside)
        self.assertEqual(self.apply(token).status_code, 403)

    def test_full_selection_uses_one_proof_and_preserves_every_other_answer(self):
        ids = [10**15 + i for i in range(500)]
        PartnerProgramUserProfile.objects.bulk_create([
            PartnerProgramUserProfile(pk=pk, partner_program=self.program, user=None,
                                      partner_program_data={"old": "Ответ"})
            for pk in ids
        ])
        preview = self.get_preview(ids)
        self.assertEqual(preview["participant_count"], 500)
        token = preview["preview_token"]
        self.assertGreater(len(token), 4000)
        self.assertEqual(self.apply(token, ids[:-1]).status_code, 409)
        self.assertEqual(self.apply(token, ids).data, {"removed": 500})
        self.staying.refresh_from_db()
        self.assertEqual(self.staying.partner_program_data, {"old": "Сохранится"})

    def test_admin_large_selection_renders_preview_before_applying(self):
        admin = Client()
        admin.force_login(self.manager)
        ids = [
            PartnerProgramUserProfile.objects.create(
                partner_program=self.program, user=None, partner_program_data={}
            ).pk
            for _ in range(54)
        ]
        preview = admin.post(reverse(LIST_URL), {
            "action": "preview_registration_removal", "_selected_action": ids, "index": "0",
        })
        self.assertContains(preview, 'name="registration"', count=len(ids))
        self.assertEqual(PartnerProgramUserProfile.objects.filter(pk__in=ids).count(), len(ids))
        confirm_url = reverse(REMOVAL_URL, args=[self.program.pk])
        self.assertContains(preview, f'action="{confirm_url}"')
        applied = admin.post(confirm_url, {
            "registration": ids, "preview_token": preview.context["preview"]["preview_token"],
        })
        self.assertEqual(applied.status_code, 302)
        self.assertFalse(PartnerProgramUserProfile.objects.filter(pk__in=ids).exists())

    def test_admin_action_requires_csrf_and_new_preview_after_answer_changes(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.manager)
        one_url = reverse(
            "admin:partner_programs_partnerprogramuserprofile_change", args=[self.ids[0]]
        )
        page = client.get(one_url)
        self.assertContains(page, "Удалить регистрацию")
        list_url = reverse(LIST_URL)
        selection = client.post(
            list_url,
            {
                "action": "preview_registration_removal",
                "_selected_action": self.ids,
                "index": "0",
                "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            },
        )
        destination = (
            reverse(REMOVAL_URL, args=[self.program.pk])
            + "?"
            + urlencode([("registration", id) for id in self.ids])
        )
        self.assertRedirects(selection, destination)
        preview = client.get(destination)
        self.assertContains(preview, "Проект исчезнет из рейтинга")
        self.assertContains(preview, "ответы на анкету этой программы")
        self.assertContains(preview, "Удаляем из команды: Участник")
        self.assertContains(preview, "Заявка уже сдана. Сохраненные оценки не изменятся.")
        token = preview.context["preview"]["preview_token"]
        missing_csrf = client.post(destination, {"preview_token": token})
        self.assertEqual(missing_csrf.status_code, 403)
        self.leader_profile.partner_program_data = {"answer": "Уточнённый ответ"}
        self.leader_profile.save()
        form = {"preview_token": token, "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        changed = client.post(destination, form)
        self.assertContains(changed, "Проверьте последствия ещё раз", status_code=409)
        self.leader_profile.refresh_from_db()
        form["preview_token"] = changed.context["preview"]["preview_token"]
        success = client.post(destination, form)
        self.assertRedirects(success, list_url + f"?partner_program__id__exact={self.program.pk}")
        self.assertFalse(PartnerProgramUserProfile.objects.filter(pk__in=self.ids).exists())
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(destination).status_code, 403)

    def test_legacy_admin_delete_redirects_and_never_uses_an_unscoped_delete(self):
        self.client.force_login(self.manager)
        native = reverse(
            "admin:partner_programs_partnerprogramuserprofile_delete", args=[self.ids[0]]
        )
        response = self.client.post(native, {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("remove-registrations", response.url)
        self.leader_profile.refresh_from_db()

    def test_removes_an_orphan_registration_without_touching_projects(self):
        orphan = create_program_member(self.program)
        orphan.user = None
        orphan.save(update_fields=["user"])
        preview = self.get_preview([orphan.pk])
        self.assertEqual(preview["participants"], [{"id": orphan.pk, "name": "Аккаунт удалён"}])
        self.assertEqual(preview["projects"], [])
        self.assertEqual(preview["team_changes"], [])
        result = self.apply(preview["preview_token"], [orphan.pk])
        self.assertEqual(result.status_code, 200, result.data)
        self.assertFalse(PartnerProgramUserProfile.objects.filter(pk=orphan.pk).exists())
        self.assertEqual(self.rating(), {"Проект лидера": 1, "Проект команды": 2})
