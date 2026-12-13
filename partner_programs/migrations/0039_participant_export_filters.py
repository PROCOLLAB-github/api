from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("partner_programs", "0038_program_project_form")]

    operations = [
        migrations.AddField(
            model_name="participantexportjob",
            name="filters",
            field=models.JSONField(default=dict, blank=True),
        ),
    ]
