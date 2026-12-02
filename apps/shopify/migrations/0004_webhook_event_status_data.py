"""V2-11 (2/3): fill status and correlation_id for existing rows."""

import uuid

from django.db import migrations


def forwards(apps, schema_editor):
    Event = apps.get_model("shopify", "ShopifyWebhookEvent")
    Event.objects.filter(processed=True).update(status="succeeded")
    Event.objects.filter(processed=False).update(status="pending")
    # AddField evaluates the uuid4 default once, so existing rows would share it.
    for event in Event.objects.only("pk").iterator():
        Event.objects.filter(pk=event.pk).update(correlation_id=uuid.uuid4())


def backwards(apps, schema_editor):
    Event = apps.get_model("shopify", "ShopifyWebhookEvent")
    Event.objects.filter(status="succeeded").update(processed=True)


class Migration(migrations.Migration):

    dependencies = [
        ("shopify", "0003_webhook_event_state_machine"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
