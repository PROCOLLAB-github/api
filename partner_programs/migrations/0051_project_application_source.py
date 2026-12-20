import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def bound_lock_wait(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET LOCAL lock_timeout = '5s'")


def keep_copies_on_source_deletion(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    Link = apps.get_model("partner_programs", "PartnerProgramProject")
    field = Link._meta.get_field("source_project")
    table = schema_editor.quote_name(Link._meta.db_table)
    target = schema_editor.quote_name(field.target_field.model._meta.db_table)
    column = schema_editor.quote_name(field.column)
    target_column = schema_editor.quote_name(field.target_field.column)
    with schema_editor.connection.cursor() as cursor:
        constraints = schema_editor.connection.introspection.get_constraints(
            cursor, Link._meta.db_table
        )
    for name, constraint in constraints.items():
        if constraint["columns"] == [field.column] and constraint["foreign_key"]:
            schema_editor.execute(
                f"ALTER TABLE {table} DROP CONSTRAINT {schema_editor.quote_name(name)}"
            )
    schema_editor.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT project_application_source_set_null "
        f"FOREIGN KEY ({column}) REFERENCES {target} ({target_column}) "
        "ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED"
    )


def prevent_losing_source_links(apps, schema_editor):
    Link = apps.get_model("partner_programs", "PartnerProgramProject")
    if schema_editor.connection.vendor == "postgresql":
        bound_lock_wait(apps, schema_editor)
        table = schema_editor.quote_name(Link._meta.db_table)
        schema_editor.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
    if Link.objects.using(schema_editor.connection.alias).filter(
        models.Q(is_application_copy=True) | models.Q(source_project__isnull=False)
    ).exists():
        raise IrreversibleError(
            "Есть копии заявок. Откатите код, сохранив схему базы."
        )


class Migration(migrations.Migration):
    dependencies = [("partner_programs", "0050_backfill_legacy_submitted_forms")]

    operations = [
        migrations.RunPython(bound_lock_wait, migrations.RunPython.noop),
        migrations.AddField(
            model_name="partnerprogramproject",
            name="source_project",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="program_copies",
                to="projects.project",
                verbose_name="Исходный проект",
            ),
        ),
        # A nullable marker distinguishes old rows without a table backfill.
        # The previous API can still insert links without mentioning it.
        migrations.AddField(
            model_name="partnerprogramproject",
            name="is_application_copy",
            field=models.BooleanField(
                blank=True, editable=False, null=True, verbose_name="Копия заявки"
            ),
        ),
        migrations.RunPython(keep_copies_on_source_deletion, prevent_losing_source_links),
    ]
