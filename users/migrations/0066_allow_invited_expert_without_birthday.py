from django.db import migrations, models

import users.validators


class Migration(migrations.Migration):
    dependencies = [("users", "0065_expand_university_directory")]

    operations = [
        migrations.AlterField(
            model_name="customuser",
            name="birthday",
            field=models.DateField(
                null=True, validators=[users.validators.user_birthday_validator]
            ),
        ),
    ]
