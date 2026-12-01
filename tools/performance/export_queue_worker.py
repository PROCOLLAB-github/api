"""Celery child process for the isolated participant export benchmark."""

import os
import sys
from pathlib import Path

from .isolation import DATABASE, TEST_DATABASE, require_isolated_settings

BROKER = "redis://127.0.0.1:6379/15"


def queue_name():
    variant = os.environ.get("PROCOLLAB_PERF_VARIANT")
    if variant not in {"baseline", "candidate"}:
        raise RuntimeError("Export worker requires a known benchmark variant")
    return f"overview-performance-{variant}"


def main():
    import django
    from celery.signals import worker_ready
    from django.conf import settings
    from django.db import connection

    require_isolated_settings(database_name=DATABASE)
    media_root, ready_path = map(Path, sys.argv[1:])
    if (
        not media_root.is_dir()
        or not media_root.name.startswith("procollab-perf-")
        or ready_path.parent != media_root
        or settings.DEBUG
    ):
        raise RuntimeError("Export worker requires temporary storage on the isolated runner")

    connection.settings_dict["NAME"] = TEST_DATABASE
    settings.MEDIA_ROOT = str(media_root)
    settings.CELERY_BROKER_URL = BROKER
    settings.CELERY_RESULT_BACKEND = "cache+memory://"
    settings.CELERY_TASK_ALWAYS_EAGER = False
    queue = queue_name()
    settings.CELERY_TASK_DEFAULT_QUEUE = queue
    settings.CELERY_WORKER_PREFETCH_MULTIPLIER = 1
    django.setup()
    from procollab.celery import app

    # Refuse to start if the worker cannot see the runner's test database.
    connection.ensure_connection()
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        if cursor.fetchone() != (TEST_DATABASE,):
            raise RuntimeError("Export worker connected to an unexpected database")
    connection.close()

    @worker_ready.connect(weak=False)
    def mark_ready(**kwargs):
        ready_path.touch()

    app.worker_main(
        [
            "worker",
            "--pool=prefork",
            "--concurrency=2",
            f"--queues={queue}",
            "--without-gossip",
            "--without-mingle",
            "--without-heartbeat",
            "--loglevel=INFO",
        ]
    )


if __name__ == "__main__":
    main()
