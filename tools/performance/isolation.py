"""Require an isolated Actions runner before the benchmark uses any service."""

import os

from django.conf import settings
from django.db import connection

LOOPBACK = "127.0.0.1"
DATABASE = "procollab_ci"
TEST_DATABASE = "test_procollab_ci"
OPT_IN = "PROCOLLAB_PERF_PARTICIPANT_QUEUE"
QA_REF = "refs/heads/qa/prod-participant-export-queue-20261201"


def require_ci_run():
    if (
        os.environ.get(OPT_IN) != "1"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REF") != QA_REF
        or os.environ.get("DJANGO_SETTINGS_MODULE") != "procollab.settings_ci"
    ):
        raise RuntimeError("Benchmark requires the opt-in QA branch in GitHub Actions")


def require_local_postgres():
    database = connection.settings_dict
    if (
        connection.vendor != "postgresql"
        or database["HOST"] != LOOPBACK
        or str(database["PORT"]) != "5432"
        or database["USER"] != DATABASE
    ):
        raise RuntimeError("Benchmark requires the runner's loopback PostgreSQL service")


def require_isolated_settings(*, database_name):
    require_ci_run()
    require_local_postgres()
    database = connection.settings_dict
    if (
        settings.SETTINGS_MODULE != "procollab.settings_ci"
        or database["NAME"] != database_name
        or database["TEST"]["NAME"] != TEST_DATABASE
        or settings.EMAIL_BACKEND != "django.core.mail.backends.locmem.EmailBackend"
        or settings.AUTOPOSTING_ON
        or settings.NEXTGEN_SURFACE_ENABLED
    ):
        raise RuntimeError("Benchmark requires the QA branch and isolated PostgreSQL CI settings")


def require_isolated_http_database():
    # LiveServer handles HTTP on a separate thread. Check the actual database of
    # that request in addition to the test server's startup configuration check.
    require_ci_run()
    require_local_postgres()
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        if cursor.fetchone() != (TEST_DATABASE,):
            raise RuntimeError("Benchmark request is outside the isolated test database")
