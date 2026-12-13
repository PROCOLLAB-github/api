from django.db import migrations, models

from core.migration_operations import PostgreSQLRunSQL


class Migration(migrations.Migration):
    dependencies = [("partner_programs", "0038_program_project_form")]

    operations = [
        PostgreSQLRunSQL("SET LOCAL lock_timeout = '5s';", migrations.RunSQL.noop),
        migrations.AddField(
            model_name="participantexportjob",
            name="filters",
            field=models.JSONField(default=dict, blank=True),
        ),
        PostgreSQLRunSQL(
            "ALTER TABLE partner_programs_participantexportjob ALTER COLUMN filters SET DEFAULT '{}'::jsonb;",
            "ALTER TABLE partner_programs_participantexportjob ALTER COLUMN filters DROP DEFAULT;",
        ),
    ]
