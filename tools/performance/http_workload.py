"""HTTP and database isolation helpers for the Actions-only benchmark."""

import http.client
import json
from dataclasses import dataclass
from math import ceil
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.parse import urlencode

from django.conf import settings
from django.test import LiveServerTestCase, override_settings

from .fixtures import XLSX_CONTENT_TYPE
from .isolation import (
    LOOPBACK,
    TEST_DATABASE,
    require_isolated_http_database,
    require_isolated_settings,
)

PAGE_SIZE = 25
HTTP_TIMEOUT_SECONDS = 25


def require(condition, description):
    if not condition:
        raise AssertionError(description)


@dataclass(frozen=True)
class Request:
    path: str
    token: str | None
    body: bytes | None = None


@dataclass(frozen=True)
class Response:
    elapsed_ms: float
    status: int | None = None
    content_type: str = ""
    body: bytes = b""
    transport_error: str = ""


def nearest_rank(values, fraction):
    return values[ceil(len(values) * fraction) - 1] if values else None


def error_name(error):
    # Keep tokens, response bodies and exception paths out of the artifact.
    if isinstance(error, AssertionError) and error.args:
        return str(error.args[0])
    return type(error).__name__


def fetch(request, port):
    headers = {"Accept": "*/*"}
    if request.token:
        headers["Authorization"] = f"Bearer {request.token}"
    if request.body is not None:
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=HTTP_TIMEOUT_SECONDS)
    started = perf_counter()
    try:
        conn.request(
            "GET" if request.body is None else "POST",
            request.path,
            request.body,
            headers,
        )
        with conn.getresponse() as result:
            body = result.read()
            return Response(
                (perf_counter() - started) * 1000,
                result.status,
                result.headers.get_content_type(),
                body,
            )
    except (OSError, http.client.HTTPException) as error:
        return Response(
            (perf_counter() - started) * 1000, transport_error=type(error).__name__
        )
    finally:
        conn.close()


def validated(response, validate):
    if response.transport_error:
        return response.transport_error
    if response.status is None or not 200 <= response.status < 300:
        return f"HTTP {response.status}"
    try:
        validate(response)
    except Exception as error:
        return error_name(error)
    return None


def json_response(check):
    def validate(response):
        require(response.content_type == "application/json", "Unexpected JSON media type")
        check(json.loads(response.body))

    return validate


def check_xlsx_headers(response):
    require(response.content_type == XLSX_CONTENT_TYPE, "Unexpected XLSX media type")
    require(response.body.startswith(b"PK\x03\x04"), "Response is not a ZIP workbook")


def require_test_database(get_response):
    def middleware(request):
        require_isolated_http_database()
        return get_response(request)

    return middleware


class ProgramWorkloadServer(LiveServerTestCase):
    host = LOOPBACK

    @classmethod
    def setUpClass(cls):
        require_isolated_settings(database_name=TEST_DATABASE)
        media_root = cls.enterClassContext(TemporaryDirectory(prefix="procollab-perf-"))
        cls.enterClassContext(
            override_settings(
                ALLOWED_HOSTS=[LOOPBACK],
                MEDIA_ROOT=media_root,
                CELERY_BROKER_URL="memory://",
                CELERY_RESULT_BACKEND="cache+memory://",
                CELERY_TASK_ALWAYS_EAGER=True,
                PASSWORD_HASHERS=["django.contrib.auth.hashers.BCryptSHA256PasswordHasher"],
                MIDDLEWARE=(
                    "tools.performance.http_workload.require_test_database",
                    *settings.MIDDLEWARE,
                ),
            )
        )
        super().setUpClass()

    def request(self, path, *, query=None, token=None, payload=None):
        if query:
            path += "?" + urlencode(query)
        return Request(
            path,
            self.manager_token if token is None else token,
            None if payload is None else json.dumps(payload).encode(),
        )
