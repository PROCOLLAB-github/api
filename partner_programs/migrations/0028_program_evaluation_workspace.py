from django.db import migrations, models


def freeze_existing_criteria(apps, schema_editor):
    from django.utils import timezone

    db = schema_editor.connection.alias
    programs = apps.get_model("partner_programs", "PartnerProgram").objects.using(db)
    project_scores = apps.get_model("project_rates", "ProjectScore").objects.using(db)
    evaluation_scores = apps.get_model("partner_programs", "EvaluationScore").objects.using(db)
    programs.filter(
        models.Q(pk__in=project_scores.values("criteria__partner_program_id"))
        | models.Q(pk__in=evaluation_scores.values("criterion__partner_program_id"))
    ).update(evaluation_criteria_locked_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ("partner_programs", "0027_participant_export_job"),
        ("project_rates", "0003_projectexpertassignment"),
    ]

    operations = [
        migrations.AddField(
            model_name="partnerprogram",
            name="evaluation_criteria_locked_at",
            field=models.DateTimeField(null=True, editable=False),
        ),
        migrations.AddField(
            model_name="partnerprogram",
            name="evaluation_criteria_version",
            field=models.PositiveIntegerField(default=0, editable=False),
        ),
        migrations.AddField(
            model_name="partnerprogram",
            name="required_evaluators",
            field=models.PositiveIntegerField(
                blank=True,
                null=True,
                editable=False,
                verbose_name="Обязательное число оценщиков на проект",
            ),
        ),
        migrations.RunPython(freeze_existing_criteria, migrations.RunPython.noop),
    ]
