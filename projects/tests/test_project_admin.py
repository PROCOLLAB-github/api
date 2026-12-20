from django.test import TestCase
from django.urls import reverse

from partner_programs.models import PartnerProgramProject
from projects.models import Project, ProjectGoal

from .helpers import (
    create_collaborator,
    create_partner_program,
    create_project,
    create_staff_user,
    create_user,
)


class ProjectLeaderFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = create_staff_user()
        cls.leader = create_user()
        cls.draft = create_project(leader=cls.leader, name="Leader draft")
        cls.published = create_project(leader=cls.leader, name="Leader published", draft=False)
        cls.other = create_project(name="Other project")
        create_collaborator(cls.other, user=cls.leader)

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("admin:projects_project_changelist")

    def test_filters_by_leader_id_or_email(self):
        for leader in (str(self.leader.pk), self.leader.email.upper()):
            with self.subTest(leader=leader):
                response = self.client.get(self.url, {"leader": leader})
                self.assertContains(response, 'id="project-leader-filter"')
                self.assertContains(response, "Сбросить фильтр")
                self.assertCountEqual(response.context["cl"].result_list, [self.draft, self.published])

    def test_combines_with_search_and_draft_filter(self):
        response = self.client.get(self.url, {"leader": self.leader.pk, "draft__exact": "1", "q": "Leader"})

        self.assertContains(response, '<input type="hidden" name="draft__exact" value="1">', html=True)
        self.assertContains(response, 'href="?draft__exact=1&amp;q=Leader"')
        self.assertEqual(list(response.context["cl"].result_list), [self.draft])

    def test_invalid_leader_id_returns_no_projects(self):
        response = self.client.get(self.url, {"leader": "9223372036854775808"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["cl"].result_list), [])


class FrozenProjectAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = create_staff_user()
        cls.source = create_project(name="Исходный проект")
        cls.copy = create_project(name="Конкурсная копия", leader=cls.source.leader)
        program = create_partner_program(is_competitive=True)
        cls.application = PartnerProgramProject.objects.create(
            partner_program=program,
            project=cls.copy,
            source_project=cls.source,
            is_application_copy=True,
            submitted=True,
        )
        cls.goal = ProjectGoal.objects.create(
            project=cls.copy, title="Цель заявки", responsible=cls.source.leader
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_submitted_copy_and_its_inlines_are_read_only_in_project_admin(self):
        url = reverse("admin:projects_project_change", args=[self.copy.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["has_change_permission"])
        self.assertFalse(response.context["has_delete_permission"])
        for inline in response.context["inline_admin_formsets"]:
            self.assertFalse(inline.has_add_permission)
            self.assertFalse(inline.has_change_permission)
            self.assertFalse(inline.has_delete_permission)

        payload = {"name": "Изменённая копия", "_save": "1"}
        for inline in response.context["inline_admin_formsets"]:
            prefix = inline.formset.prefix
            payload.update({
                f"{prefix}-TOTAL_FORMS": 1 if inline.opts.model is ProjectGoal else 0,
                f"{prefix}-INITIAL_FORMS": 1 if inline.opts.model is ProjectGoal else 0,
            })
            if inline.opts.model is ProjectGoal:
                payload[f"{prefix}-0-id"] = self.goal.pk
                payload[f"{prefix}-0-DELETE"] = "on"
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        self.copy.refresh_from_db()
        self.assertNotEqual(self.copy.name, "Изменённая копия")
        self.assertTrue(ProjectGoal.objects.filter(pk=self.goal.pk).exists())
        self.assertEqual(
            self.client.post(
                reverse("admin:projects_project_delete", args=[self.copy.pk]), {"post": "yes"}
            ).status_code,
            403,
        )
        self.assertTrue(Project.objects.filter(pk=self.copy.pk).exists())

    def test_original_and_draft_keep_admin_controls(self):
        source_response = self.client.get(
            reverse("admin:projects_project_change", args=[self.source.pk])
        )
        self.assertTrue(source_response.context["has_change_permission"])
        self.assertTrue(
            all(
                inline.has_change_permission
                for inline in source_response.context["inline_admin_formsets"]
            )
        )
        self.application.submitted = False
        self.application.save(update_fields=["submitted"])
        copy_response = self.client.get(
            reverse("admin:projects_project_change", args=[self.copy.pk])
        )
        self.assertTrue(copy_response.context["has_change_permission"])

    def test_direct_goal_admin_rejects_writes_and_reassignment_to_submitted_copy(self):
        goal_url = reverse("admin:projects_projectgoal_change", args=[self.goal.pk])
        self.assertEqual(
            self.client.post(goal_url, {"title": "Изменённая цель", "_save": "1"}).status_code, 403
        )
        original_goal = ProjectGoal.objects.create(
            project=self.source, title="Цель исходника", responsible=self.source.leader
        )
        changed = self.client.post(
            reverse("admin:projects_projectgoal_change", args=[original_goal.pk]),
            {
                "project": self.copy.pk,
                "title": original_goal.title,
                "responsible": self.source.leader_id,
                "_save": "1",
            },
        )
        self.assertEqual(changed.status_code, 403)
        original_goal.refresh_from_db()
        self.assertEqual(original_goal.project_id, self.source.pk)

    def test_application_admin_keeps_submission_state_and_uses_dedicated_actions(self):
        url = reverse(
            "admin:partner_programs_partnerprogramproject_change", args=[self.application.pk]
        )
        self.assertEqual(self.client.post(url, {"_save": "1"}).status_code, 403)
        self.application.refresh_from_db()
        self.assertTrue(self.application.submitted)

        self.application.submitted = False
        self.application.save(update_fields=["submitted"])
        draft = self.client.get(url)
        parent_form = draft.context["adminform"].form
        self.assertNotIn("submitted", parent_form.fields)
        self.assertNotIn("project", parent_form.fields)
        self.assertFalse(draft.context["has_delete_permission"])
