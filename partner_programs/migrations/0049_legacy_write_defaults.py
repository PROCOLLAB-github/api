from django.db import migrations, transaction

DEFAULTS = {
    "files_userfile": {"detected_mime_type": "''"},
    "partner_programs_partnerprogram": {
        "project_sections": "'{}'::jsonb",
        "solution_storage_mode": "'legacy_project'",
        "solution_creation_enabled": "FALSE",
    },
    "partner_programs_partnerprogramfield": {
        "is_visible": "TRUE",
        "position": "0",
        "purpose": "'other'",
        "validation": "'{}'::jsonb",
    },
    "partner_programs_participantexportjob": {"filters": "'{}'::jsonb"},
}


def restore_legacy_write_defaults(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return

    quote = schema_editor.quote_name
    for table, defaults in DEFAULTS.items():
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT attname
                FROM pg_attribute
                WHERE attrelid = %s::regclass
                  AND attname = ANY(%s)
                  AND NOT atthasdef
                """,
                [table, list(defaults)],
            )
            missing = {name for (name,) in cursor.fetchall()}
        if missing:
            changes = ", ".join(
                f"ALTER COLUMN {quote(column)} SET DEFAULT {value}"
                for column, value in defaults.items()
                if column in missing
            )
            with transaction.atomic(using=connection.alias):
                schema_editor.execute("SET LOCAL lock_timeout = '5s'")
                schema_editor.execute(f"ALTER TABLE {quote(table)} {changes}")


class Migration(migrations.Migration):
    # The original migrations may already be applied on a candidate database.
    atomic = False
    dependencies = [
        ("files", "0008_userfile_detected_mime_type"),
        ("partner_programs", "0048_solution_registration_removal_audit"),
    ]

    operations = [
        migrations.RunPython(
            restore_legacy_write_defaults, migrations.RunPython.noop, atomic=False
        ),
    ]
