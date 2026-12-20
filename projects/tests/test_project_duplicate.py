from unittest.mock import patch

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient

from files.admin import UserFileAdmin
from files.models import UserFile
from partner_programs.models import PartnerProgramProject, PartnerProgramUserProfile
from projects.models import Collaborator, Project

from .helpers import (
    add_program_member,
    create_collaborator,
    create_partner_program,
    create_project,
    create_user,
)


class ProjectDuplicateToProgramRegressionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = create_user(prefix="project-duplicate-user")
        self.program = create_partner_program(name="Duplicate target program")
        add_program_member(self.program, self.user)
        self.client.force_authenticate(self.user)

    def test_duplicate_project_copies_data_collaborators_and_binds_to_program(self):
        original_project = create_project(
            leader=self.user,
            name="Original project",
            description="Original project description",
            draft=False,
            is_public=True,
        )
        original_project.region = "Moscow"
        original_project.actuality = "Important problem"
        original_project.problem = "Known bottleneck"
        original_project.target_audience = "Researchers"
        original_project.presentation_address = "https://example.test/deck.pdf"
        original_project.trl = 5
        original_project.save()

        teammate = create_user(prefix="project-duplicate-teammate")
        create_collaborator(
            original_project,
            user=teammate,
            role="Engineer",
            specialization="Backend",
        )

        response = self.client.post(
            "/projects/assign-to-program/",
            {
                "project_id": original_project.id,
                "partner_program_id": self.program.id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        new_project = Project.objects.get(pk=response.data["new_project_id"])
        self.assertNotEqual(new_project.id, original_project.id)
        self.assertEqual(new_project.name, original_project.name)
        self.assertEqual(new_project.description, original_project.description)
        self.assertEqual(new_project.region, original_project.region)
        self.assertEqual(new_project.actuality, original_project.actuality)
        self.assertEqual(new_project.problem, original_project.problem)
        self.assertEqual(new_project.target_audience, original_project.target_audience)
        self.assertEqual(new_project.trl, original_project.trl)
        self.assertEqual(new_project.industry, original_project.industry)
        self.assertEqual(new_project.leader, self.user)
        self.assertEqual(new_project.presentation_address, original_project.presentation_address)
        self.assertTrue(new_project.draft)
        self.assertFalse(new_project.is_public)
        self.assertTrue(
            PartnerProgramProject.objects.filter(
                project=new_project,
                partner_program=self.program,
                source_project=original_project,
            ).exists()
        )
        self.assertTrue(
            Collaborator.objects.filter(
                project=new_project,
                user=teammate,
                role="Engineer",
                specialization="Backend",
            ).exists()
        )

    def test_selectable_projects_include_leaders_drafts_and_exclude_copies_and_other_leaders(self):
        source = create_project(leader=self.user, draft=True, is_public=False)
        copy = create_project(leader=self.user, draft=True, is_public=False)
        PartnerProgramProject.objects.create(
            partner_program=self.program, project=copy, source_project=source,
            is_application_copy=True,
        )
        other = create_project(leader=create_user(), draft=True, is_public=False)
        create_collaborator(other, user=self.user)
        reply = self.client.get("/auth/users/projects/?application_sources=true")

        self.assertEqual(reply.status_code, 200)
        self.assertEqual([row["id"] for row in reply.data["results"]], [source.pk])

    def test_competitive_copy_checks_team_registration_limits_and_keeps_source(self):
        self.program.is_competitive = True
        self.program.legacy_team_min_size = 2
        self.program.save(update_fields=["is_competitive", "legacy_team_min_size"])
        source = create_project(leader=self.user, draft=True)
        teammate = create_user()
        create_collaborator(source, user=teammate)
        data = {"project_id": source.pk, "partner_program_id": self.program.pk}
        url = "/projects/assign-to-program/"

        skipped = self.client.post(url, data, format="json")
        self.assertEqual(skipped.status_code, 409)
        self.assertEqual(skipped.data["code"], "not_program_member")
        self.assertEqual(Project.objects.count(), 1)

        add_program_member(self.program, teammate)
        copied = self.client.post(url, data, format="json")
        self.assertEqual(copied.status_code, 201)
        link = PartnerProgramProject.objects.get(pk=copied.data["program_link_id"])
        self.assertEqual(link.source_project_id, source.pk)
        self.assertEqual(
            set(link.project.collaborator_set.values_list("user_id", flat=True)),
            {self.user.pk, teammate.pk},
        )
        repeat = self.client.post(url, data, format="json")
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.data["program_link_id"], link.pk)

        submission = f"/programs/partner-program-projects/{link.pk}/submit/"
        PartnerProgramUserProfile.objects.filter(partner_program=self.program, user=teammate).delete()
        blocked = self.client.post(submission)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.data["code"], "not_program_member")
        add_program_member(self.program, teammate)
        self.assertEqual(self.client.post(submission).status_code, 200)
        repeat = self.client.post(url, data, format="json")
        self.assertFalse(repeat.data["can_edit"])

        self.client.force_authenticate(teammate)
        blocked = self.client.delete(f"/projects/{link.project_id}/collaborators/leave/")
        self.assertEqual(blocked.status_code, 403)
        original_leave = self.client.delete(f"/projects/{source.pk}/collaborators/leave/")
        self.assertEqual(original_leave.status_code, 204)

    @patch("files.admin.UserFileAdmin.cdn")
    @patch("files.views.FileView.cdn")
    def test_api_and_admin_keep_files_used_by_a_competitive_copy(self, api_cdn, admin_cdn):
        self.program.is_competitive = True
        self.program.save(update_fields=["is_competitive"])
        attachment = UserFile.objects.create(link="https://example.test/deck.pdf", user=self.user)
        free_file = UserFile.objects.create(link="https://example.test/ordinary.pdf", user=self.user)
        source = create_project(leader=self.user, draft=True)
        source.presentation_address = attachment.link
        source.save(update_fields=["presentation_address"])
        copy = self.client.post(
            "/projects/assign-to-program/",
            {"project_id": source.pk, "partner_program_id": self.program.pk},
            format="json",
        )
        self.assertEqual(copy.status_code, 201)
        rejected = self.client.delete(f"/files/?link={attachment.link}")
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.data["code"], "project_application_file_in_use")
        api_cdn.delete.assert_not_called()

        updated = self.client.patch(
            f"/projects/{source.pk}/", {"presentation_address": None, "draft": True},
            format="json",
        )
        self.assertEqual(updated.status_code, 200, updated.data)
        contest_copy = Project.objects.get(pk=copy.data["new_project_id"])
        self.assertEqual(contest_copy.presentation_address, attachment.link)
        self.assertEqual(self.client.delete(f"/files/?link={attachment.link}").status_code, 409)

        request = RequestFactory().post("/")
        request.user = create_user()
        request.user.is_staff = request.user.is_superuser = True
        file_admin = UserFileAdmin(UserFile, admin.site)
        _, _, _, protected = file_admin.get_deleted_objects([attachment], request)
        self.assertTrue(any("проекте конкурсной программы" in message for message in protected))
        with self.assertRaises(PermissionDenied):
            file_admin.delete_model(request, attachment)
        with self.assertRaises(PermissionDenied):
            file_admin.delete_queryset(
                request, UserFile.objects.filter(pk__in=[attachment.pk, free_file.pk])
            )
        admin_cdn.delete.assert_not_called()

        self.assertEqual(self.client.delete(f"/files/?link={free_file.link}").status_code, 204)
        api_cdn.delete.assert_called_once_with(free_file.link)
        self.assertTrue(UserFile.objects.filter(pk=attachment.pk).exists())
        self.assertFalse(UserFile.objects.filter(pk=free_file.pk).exists())

    def test_non_leader_cannot_duplicate_project_to_program(self):
        other_leader = create_user(prefix="project-duplicate-other-leader")
        original_project = create_project(leader=other_leader)

        response = self.client.post(
            "/projects/assign-to-program/",
            {
                "project_id": original_project.id,
                "partner_program_id": self.program.id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            PartnerProgramProject.objects.filter(
                project__name=original_project.name,
                partner_program=self.program,
            ).exists()
        )
