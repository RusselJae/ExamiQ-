from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("users", "0033_clear_placeholder_middle_names"),
    ]

    operations = [
        migrations.AddField(
            model_name="pendingstudentregistration",
            name="student_name",
            field=models.CharField(
                blank=True,
                default="",
                help_text=(
                    "Student name recorded by faculty when the pending account is added."
                ),
                max_length=200,
            ),
        ),
    ]
