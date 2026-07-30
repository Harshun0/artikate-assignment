from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="FailedJob",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("task_id", models.CharField(db_index=True, max_length=255, unique=True)),
                ("task_name", models.CharField(max_length=255)),
                ("args", models.JSONField(default=list)),
                ("kwargs", models.JSONField(default=dict)),
                ("error", models.TextField()),
                ("failed_at", models.DateTimeField(auto_now_add=True)),
                ("retried", models.BooleanField(default=False)),
            ],
            options={
                "verbose_name": "Failed Job",
                "verbose_name_plural": "Failed Jobs",
                "ordering": ["-failed_at"],
            },
        ),
        migrations.CreateModel(
            name="EmailSendLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("order_id", models.IntegerField(db_index=True)),
                ("email_type", models.CharField(max_length=50)),
                ("status", models.CharField(
                    choices=[("pending", "Pending"), ("sent", "Sent"), ("failed", "Failed")],
                    default="pending",
                    max_length=20,
                )),
                ("task_id", models.CharField(blank=True, max_length=255, null=True)),
                ("sent_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "verbose_name": "Email Send Log",
                "verbose_name_plural": "Email Send Logs",
            },
        ),
        migrations.AlterUniqueTogether(
            name="emailsendlog",
            unique_together={("order_id", "email_type")},
        ),
    ]
