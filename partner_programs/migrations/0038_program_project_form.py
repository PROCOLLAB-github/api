from django.db import migrations, models


from core.migration_operations import PostgreSQLRunSQL


class Migration(migrations.Migration):
    dependencies = [("partner_programs", "0037_project_team_limits")]

    operations = [
        PostgreSQLRunSQL("SET LOCAL lock_timeout = '5s';", migrations.RunSQL.noop),
        migrations.AddField(
            model_name="partnerprogram",
            name="project_sections",
            field=models.JSONField(blank=True, default=dict, verbose_name="Разделы проекта"),
        ),
        migrations.AddField(
            model_name="partnerprogramfield",
            name="is_visible",
            field=models.BooleanField(default=True, verbose_name="Показывать в форме"),
        ),
        migrations.AlterField(
            model_name="partnerprogramfield",
            name="field_type",
            field=models.CharField(
                choices=[
                    ("text", "Однострочный текст"),
                    ("textarea", "Многострочный текст"),
                    ("checkbox", "Чекбокс"),
                    ("select", "Выпадающий список"),
                    ("radio", "Радио-кнопка"),
                    ("file", "Файл"),
                    ("url", "Ссылка"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="partnerprogramproject",
            name="submitted_form",
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
        PostgreSQLRunSQL(
            [
                "ALTER TABLE partner_programs_partnerprogram ALTER COLUMN project_sections SET DEFAULT '{}'::jsonb;",
                "ALTER TABLE partner_programs_partnerprogramfield ALTER COLUMN is_visible SET DEFAULT TRUE;",
            ],
            [
                "ALTER TABLE partner_programs_partnerprogram ALTER COLUMN project_sections DROP DEFAULT;",
                "ALTER TABLE partner_programs_partnerprogramfield ALTER COLUMN is_visible DROP DEFAULT;",
            ],
        ),
    ]
