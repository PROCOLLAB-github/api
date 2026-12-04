from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from files.models import UserFile
from files.typings import FileInfo
from partner_programs.models import PartnerProgramMaterial
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import create_partner_program, create_user


@override_settings(NEXTGEN_SURFACE_ENABLED=False)
class ProgramMaterialsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        manager_group, _ = Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)
        manager_group.permissions.add(
            Permission.objects.get(codename="change_partnerprogram")
        )
        cls.manager = create_user(is_staff=True, is_active=True)
        cls.manager.groups.add(manager_group)
        cls.second_manager = create_user(is_active=True)
        cls.outsider = create_user(is_staff=True, is_active=True)
        cls.outsider.groups.add(manager_group)
        cls.program = create_partner_program()
        cls.program.managers.add(cls.manager, cls.second_manager)
        cls.other_program = create_partner_program()
        cls.other_program.managers.add(cls.outsider)
        cls.file = UserFile.objects.create(
            user=cls.manager,
            link="https://cdn.example.com/rules.pdf",
            name="rules",
            extension="pdf",
        )
        cls.other_file = UserFile.objects.create(
            user=cls.outsider,
            link="https://cdn.example.com/other.pdf",
            name="other",
            extension="pdf",
        )

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.client.force_login(self.manager)
        self.list_url = self.api_url(self.program)

    @staticmethod
    def api_url(program, material_id=None):
        if material_id is not None:
            return reverse(
                "partner_programs:management-material", args=[program.pk, material_id]
            )
        return reverse("partner_programs:management-materials", args=[program.pk])

    def add_link(self):
        response = self.api.post(
            self.list_url,
            {"title": "Регламент", "url": "https://example.com/rules"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        return response.json()

    def test_api_edit_and_delete_remain_visible_to_admin_and_keep_user_file(self):
        created = self.add_link()
        detail = self.api_url(self.program, created["id"])
        change = self.api.patch(
            detail,
            {
                "title": "Новая версия",
                "file": self.file.pk,
                "expected_updated_at": created["updated_at"],
            },
            format="json",
        )
        self.assertEqual(change.status_code, 200, change.data)
        body = change.json()
        self.assertIsNone(body["url"])
        self.assertEqual(body["file"]["id"], self.file.pk)
        public = APIClient().get(f"/programs/{self.program.pk}/")
        self.assertIn(
            {"title": "Новая версия", "url": self.file.pk}, public.json()["materials"]
        )
        admin_list = reverse("admin:program_materials", args=[self.program.pk])
        self.assertContains(self.client.get(admin_list), "Новая версия")
        self.api.force_authenticate(self.second_manager)
        self.assertEqual(
            self.api.patch(
                detail,
                {
                    "title": "Сохранён файл",
                    "file": self.file.pk,
                    "expected_updated_at": body["updated_at"],
                },
                format="json",
            ).status_code,
            200,
        )
        stale = self.api.delete(
            detail + "?" + urlencode({"expected_updated_at": created["updated_at"]})
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["code"], "stale_material")
        latest = self.api.get(self.list_url).json()[0]
        self.assertEqual(
            self.api.delete(
                detail + "?" + urlencode({"expected_updated_at": latest["updated_at"]})
            ).status_code,
            204,
        )
        self.assertTrue(UserFile.objects.filter(pk=self.file.pk).exists())
        self.assertEqual(self.api.get(self.list_url).json(), [])

    def test_program_scope_and_source_validation(self):
        material = self.add_link()
        foreign = self.api_url(self.other_program)
        self.assertEqual(self.api.get(foreign).status_code, 403)
        self.api.force_authenticate(self.outsider)
        wrong_material = self.api_url(self.other_program, material["id"])
        self.assertEqual(
            self.api.patch(
                wrong_material,
                {
                    "title": "Проверка",
                    "url": "https://example.com/",
                    "expected_updated_at": material["updated_at"],
                },
                format="json",
            ).status_code,
            404,
        )
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.get(
                reverse("admin:program_materials", args=[self.program.pk])
            ).status_code,
            404,
        )
        self.api.force_authenticate(self.manager)
        for sources in (
            {},
            {"file": self.other_file.pk},
            {"url": "ftp://example.com/rules"},
            {"url": "https://example.com/rules", "file": self.file.pk},
        ):
            with self.subTest(sources=sources):
                self.assertEqual(
                    self.api.post(
                        self.list_url, {"title": "Правила", **sources}, format="json"
                    ).status_code,
                    400,
                )
        self.assertEqual(len(self.api.get(self.list_url).json()), 1)

    @patch("partner_programs.services.program_materials.uploads_cdn.upload")
    def test_admin_can_upload_and_detach_file_and_keeps_stale_form_input(self, upload):
        upload.return_value = FileInfo(
            url="https://cdn.example.com/example.pdf",
            name="example",
            extension="pdf",
            mime_type="application/pdf",
            size=3,
        )
        add = reverse("admin:program_material_add", args=[self.program.pk])
        self.assertFalse(self.client.get(add).context["form"].is_bound)
        invalid = self.client.post(
            add, {"title": "Чужой файл", "file": self.other_file.pk}
        )
        self.assertContains(invalid, "Файл недоступен", status_code=400)
        response = self.client.post(
            add,
            {"title": "Шаблон", "upload": SimpleUploadedFile("example.pdf", b"pdf")},
        )
        self.assertEqual(response.status_code, 302)
        material = self.api.get(self.list_url).json()[0]
        self.assertEqual(material["file"]["link"], upload.return_value.url)
        edit = reverse("admin:program_material", args=[self.program.pk, material["id"]])
        edit_data = {"title": "Новый шаблон", "file": material["file"]["id"]}
        self.assertEqual(
            self.client.post(
                edit, {**edit_data, "expected_updated_at": material["updated_at"]}
            ).status_code,
            302,
        )
        stale = self.client.post(
            edit,
            {
                **edit_data,
                "title": "Мой вариант",
                "expected_updated_at": material["updated_at"],
            },
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.context["form"]["title"].value(), "Мой вариант")
        remove = reverse(
            "admin:program_material_delete", args=[self.program.pk, material["id"]]
        )
        confirmation = self.client.get(remove)
        self.assertContains(confirmation, "Загруженный файл сохранится")
        self.assertTrue(PartnerProgramMaterial.objects.filter(pk=material["id"]).exists())
        current_version = confirmation.context["form"]["expected_updated_at"].value()
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.manager)
        self.assertEqual(
            csrf.post(remove, {"expected_updated_at": current_version}).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                remove, {"expected_updated_at": current_version}
            ).status_code,
            302,
        )
        self.assertTrue(
            UserFile.objects.filter(
                pk=upload.return_value.url, user=self.manager
            ).exists()
        )
        self.assertEqual(self.api.get(self.list_url).json(), [])
        self.assertEqual(
            list(
                LogEntry.objects.filter(user=self.manager)
                .order_by("pk")
                .values_list("action_flag", flat=True)
            ),
            [ADDITION, CHANGE, DELETION],
        )

    def test_existing_admin_entry_points_use_the_program_materials_page(self):
        created = self.add_link()
        program_url = reverse(
            "admin:partner_programs_partnerprogram_change", args=[self.program.pk]
        )
        list_url = reverse("admin:program_materials", args=[self.program.pk])
        self.assertContains(self.client.get(program_url), list_url)
        name = "admin:partner_programs_partnerprogrammaterial"
        detail = reverse(f"{name}_change", args=[created["id"]])
        target = reverse("admin:program_material", args=[self.program.pk, created["id"]])
        self.assertRedirects(self.client.get(detail), target)
        chooser_url = reverse(f"{name}_add")
        self.assertContains(self.client.get(chooser_url), self.program.name)
        self.assertRedirects(
            self.client.post(chooser_url, {"program": self.program.pk}),
            reverse("admin:program_material_add", args=[self.program.pk]),
        )
