from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("partner_programs", "0049_participant_export_job")]

    operations = [
        migrations.AddField(
            model_name="partnerprogramproject",
            name="original_case_name",
            field=models.TextField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="programsolution",
            name="original_case_name",
            field=models.TextField(blank=True, editable=False, null=True),
        ),
    ]
