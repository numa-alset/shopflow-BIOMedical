"""V2-11 (3/3): drop the old boolean and index the worker's due-events query."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("shopify", "0004_webhook_event_status_data"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="shopifywebhookevent",
            name="processed",
        ),
        migrations.AddIndex(
            model_name="shopifywebhookevent",
            index=models.Index(
                fields=["status", "next_attempt_at"], name="webhook_event_due_idx"
            ),
        ),
    ]
