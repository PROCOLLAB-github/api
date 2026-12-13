from django.db import migrations, models

from core.migration_operations import PostgreSQLRunSQL


class Migration(migrations.Migration):
    dependencies = [("files", "0007_auto_20230929_1727")]

    operations = [
        PostgreSQLRunSQL("SET LOCAL lock_timeout = '5s';", migrations.RunSQL.noop),
        migrations.AddField(
            model_name="userfile",
            name="detected_mime_type",
            field=models.CharField(blank=True, default="", max_length=256),
        ),
        PostgreSQLRunSQL(
            "ALTER TABLE files_userfile ALTER COLUMN detected_mime_type SET DEFAULT '';",
            "ALTER TABLE files_userfile ALTER COLUMN detected_mime_type DROP DEFAULT;",
        ),
    ]
