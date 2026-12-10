import os

from celery import Celery

# Same default as manage.py, so `celery -A config worker` works on a laptop. The Docker
# image sets DJANGO_SETTINGS_MODULE=config.settings.production, and setdefault never
# overrides a value that is already set.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

app = Celery("shopflow")
# Every Celery setting lives in Django settings with a CELERY_ prefix.
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
