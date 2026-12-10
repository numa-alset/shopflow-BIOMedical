import os

from celery import Celery, signals

# Same default as manage.py, so `celery -A config worker` works on a laptop. The Docker
# image sets DJANGO_SETTINGS_MODULE=config.settings.production, and setdefault never
# overrides a value that is already set.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

app = Celery("shopflow")
# Every Celery setting lives in Django settings with a CELERY_ prefix.
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


# Metrics (V2-21): with PROMETHEUS_MULTIPROC_DIR, prefork children write to shared files;
# the main process serves them on CELERY_METRICS_PORT.
@signals.worker_init.connect
def _clear_metrics(**kwargs):
    from apps.common.metrics import clear_multiprocess_dir

    clear_multiprocess_dir()


@signals.worker_ready.connect
def _serve_metrics(**kwargs):
    from django.conf import settings

    if settings.CELERY_METRICS_PORT:
        from apps.common.metrics import start_worker_metrics_server

        start_worker_metrics_server(settings.CELERY_METRICS_PORT)


@signals.worker_process_shutdown.connect
def _child_exit(pid=None, **kwargs):
    from apps.common.metrics import mark_process_dead

    mark_process_dead(pid or os.getpid())
