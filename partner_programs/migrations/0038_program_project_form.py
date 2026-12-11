from django.db import migrations, models


SECTION_KEYS = ("partners", "achievements", "vacancies", "program_data")
FIELD_KEYS = ("id", "name", "label", "field_type", "is_required", "show_filter", "help_text")


def snapshot_existing_submissions(apps, schema_editor):
    Field = apps.get_model("partner_programs", "PartnerProgramField")
    Link = apps.get_model("partner_programs", "PartnerProgramProject")
    alias = schema_editor.connection.alias
    links = Link.objects.using(alias).filter(submitted=True)
    program_ids = links.order_by("partner_program_id").values_list("partner_program_id", flat=True).distinct()
    for program_id in program_ids.iterator():
        fields = []
        for field in Field.objects.using(alias).filter(partner_program_id=program_id).order_by("pk"):
            fields.append({
                **{key: getattr(field, key) for key in FIELD_KEYS},
                "options": [option.strip() for option in (field.options or "").split("|") if option.strip()],
            })
        links.filter(partner_program_id=program_id).update(
            submitted_form={"sections": dict.fromkeys(SECTION_KEYS, True), "fields": fields}
        )


class Migration(migrations.Migration):
    dependencies = [("partner_programs", "0037_project_team_limits")]

    operations = [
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
        migrations.RunPython(snapshot_existing_submissions, migrations.RunPython.noop),
    ]
