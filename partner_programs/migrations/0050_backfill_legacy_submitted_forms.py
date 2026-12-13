from django.db import migrations, transaction

SECTION_KEYS = ("partners", "achievements", "vacancies", "program_data")
FIELD_KEYS = (
    "id",
    "name",
    "label",
    "field_type",
    "is_required",
    "show_filter",
    "help_text",
)
BATCH_SIZE = 500


def snapshot_existing_submissions(apps, schema_editor):
    Field = apps.get_model("partner_programs", "PartnerProgramField")
    Link = apps.get_model("partner_programs", "PartnerProgramProject")
    alias = schema_editor.connection.alias
    pending = Link.objects.using(alias).filter(
        submitted=True, submitted_form__isnull=True
    )
    program_ids = (
        pending.order_by("partner_program_id")
        .values_list("partner_program_id", flat=True)
        .distinct()
    )
    for program_id in program_ids.iterator():
        fields = [
            {
                **{key: getattr(field, key) for key in FIELD_KEYS},
                "options": [
                    option.strip()
                    for option in (field.options or "").split("|")
                    if option.strip()
                ],
            }
            for field in Field.objects.using(alias)
            .filter(partner_program_id=program_id)
            .order_by("pk")
        ]
        snapshot = {"sections": dict.fromkeys(SECTION_KEYS, True), "fields": fields}
        links = pending.filter(partner_program_id=program_id)
        last_id = 0
        while True:
            batch = list(
                links.filter(pk__gt=last_id)
                .order_by("pk")
                .values_list("pk", flat=True)[:BATCH_SIZE]
            )
            if not batch:
                break
            with transaction.atomic(using=alias):
                if schema_editor.connection.vendor == "postgresql":
                    schema_editor.execute("SET LOCAL lock_timeout = '5s'")
                links.filter(pk__in=batch).update(submitted_form=snapshot)
            last_id = batch[-1]


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("partner_programs", "0049_legacy_write_defaults")]

    operations = [
        migrations.RunPython(
            snapshot_existing_submissions, migrations.RunPython.noop, atomic=False
        ),
    ]
