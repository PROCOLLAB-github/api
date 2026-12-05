from datetime import date

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class NativeRegistrationMigrationTests(TransactionTestCase):
    before = [("partner_programs", "0032_organizer_invitation")]
    after = [("partner_programs", "0033_native_registration")]

    def test_existing_external_registration_survives_migration(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        try:
            apps = executor.loader.project_state(self.before).apps
            user = apps.get_model("users", "CustomUser").objects.create(
                email="registration-migration@example.org",
                password="!",
                birthday=date(2000, 1, 1),
            )
            legacy_url = "https://registration.example.org/legacy?school=42"
            legacy_schema = {"school": {"name": "Школа"}}
            program = apps.get_model("partner_programs", "PartnerProgram").objects.create(
                name="Тестовая программа",
                city="Казань",
                tag="test",
                registration_link=legacy_url,
                data_schema=legacy_schema,
            )
            legacy_answers = {"school": "Школа №42", "details": {"accepted": False}}
            enrollment = apps.get_model(
                "partner_programs", "PartnerProgramUserProfile"
            ).objects.create(
                user_id=user.pk,
                partner_program_id=program.pk,
                partner_program_data=legacy_answers,
            )

            executor = MigrationExecutor(connection)
            executor.migrate(self.after)
            apps = executor.loader.project_state(self.after).apps
            migrated = apps.get_model("partner_programs", "PartnerProgram").objects.get(
                pk=program.pk
            )
            self.assertEqual(migrated.registration_link, legacy_url)
            self.assertEqual(migrated.data_schema, legacy_schema)
            answer = apps.get_model(
                "partner_programs", "PartnerProgramUserProfile"
            ).objects.get(pk=enrollment.pk)
            self.assertEqual(answer.partner_program_data, legacy_answers)
            self.assertEqual(answer.registration_schema, {})
            self.assertFalse(
                apps.get_model("partner_programs", "ProgramRegistration").objects.exists()
            )
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
