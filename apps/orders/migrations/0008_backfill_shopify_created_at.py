from django.db import migrations
from django.db.models import F


def use_import_date(apps, schema_editor):
    """Until now every order was stored when its orders/create webhook arrived, so our
    created_at is close to the real date. The next order sync writes Shopify's value."""
    apps.get_model("orders", "Order").objects.update(shopify_created_at=F("created_at"))


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0007_order_shopify_mirror"),
    ]

    operations = [
        migrations.RunPython(use_import_date, migrations.RunPython.noop),
    ]
