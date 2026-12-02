"""V2-11 (1/3): add the status lifecycle fields.

Split into three migrations so data updates and ALTER TABLE never share a
transaction: on PostgreSQL that fails with "pending trigger events" because
of the deferred foreign key on `shop`.
"""

import uuid

from django.db import migrations, models



class Migration(migrations.Migration):

    dependencies = [
        ("shopify", "0002_shopifywebhookevent_shop_and_more"),
    ]

    operations = [
        migrations.RenameField(
            model_name="shopifywebhookevent",
            old_name="processing_error",
            new_name="last_error",
        ),
        migrations.AddField(
            model_name="shopifywebhookevent",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("processing", "Processing"),
                    ("retry", "Waiting to retry"),
                    ("succeeded", "Succeeded"),
                    ("dead", "Dead"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="shopifywebhookevent",
            name="attempts",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="shopifywebhookevent",
            name="next_attempt_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="shopifywebhookevent",
            name="correlation_id",
            field=models.UUIDField(db_index=True, default=uuid.uuid4, editable=False),
        ),
        migrations.AddField(
            model_name="shopifywebhookevent",
            name="triggered_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="shopifywebhookevent",
            name="started_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
