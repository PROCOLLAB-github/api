"""Opt-in mixed HTTP workload on the isolated PostgreSQL CI settings."""

import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
from itertools import accumulate
from pathlib import Path
from statistics import median
from threading import Barrier
from time import perf_counter, sleep, time
from unittest import skipUnless
from unittest.mock import patch
from uuid import UUID
from zoneinfo import ZoneInfo

from celery import Celery
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from openpyxl import load_workbook
from rest_framework_simplejwt.tokens import AccessToken

from partner_programs.models import (
    ParticipantExportJob,
    PartnerProgramUserProfile,
)

from . import export_queue_worker as worker
from . import http_workload as perf
from .fixtures import (
    ANSWERS,
    FIELD_ID,
    FIELD_LABEL,
    PRESSURE,
    ProgramFixture,
    build_users,
    synthetic_user,
)
from .isolation import DATABASE, OPT_IN, require_isolated_settings

OVERVIEW = "management_analytics_overview"
PARTICIPANTS = "participants_list"
ACCEPT = "participant_export_acceptance"
POLL = "participant_export_poll"
DOWNLOAD = "participant_export_download"
EXPORT_STATUSES = {"queued", "ready", "failed", "expired"}
ENROLLMENT = "authenticated_enrollment"
SIGNUP = "new_account_signup"
EXPECTED_STATUS = {
    OVERVIEW: 200,
    PARTICIPANTS: 200,
    ENROLLMENT: 201,
    SIGNUP: 201,
    ACCEPT: 202,
    POLL: 200,
    DOWNLOAD: 200,
}
BARRIER_TIMEOUT_SECONDS = 15
WRITER_CLIENTS = 6
POLL_INTERVAL_SECONDS = 3
EXPORT_TIMEOUT_SECONDS = 120
WORKER_READY_TIMEOUT_SECONDS = 45
MOSCOW = ZoneInfo("Europe/Moscow")


def load_tests(loader, tests, pattern):
    if os.environ.get(OPT_IN) == "1":
        require_isolated_settings(database_name=DATABASE)
    return tests


@dataclass(frozen=True)
class Operation:
    scenario: str
    request: perf.Request
    email: str = ""


@dataclass(frozen=True)
class Observation:
    operation: Operation
    response: perf.Response
    start: float
    end: float


@dataclass(frozen=True)
class ExportWindow:
    start: float
    end: float


@dataclass
class ExportAttempt:
    start: float
    observations: list[Observation] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    job_id: UUID | None = None
    workbook: Observation | None = None
    error: str | None = None


def summarize(observations, errors):
    latency = sorted(observation.response.elapsed_ms for observation in observations)
    statuses = Counter(
        str(observation.response.status)
        for observation in observations
        if observation.response.status is not None
    )
    return {
        "samples": len(observations),
        "latency_ms": {
            f"p{percentile}": perf.nearest_rank(latency, percentile / 100)
            for percentile in (50, 95, 99)
        },
        "median_ms": median(latency) if latency else None,
        "status_counts": dict(statuses),
        "errors": dict(errors),
    }


def overlap_seconds(left, right):
    return max(0, min(left.end, right.end) - max(left.start, right.start))


@skipUnless(os.environ.get(OPT_IN) == "1", f"Set {OPT_IN}=1 for the mixed HTTP workload")
class MixedProgramWorkloadTests(perf.ProgramWorkloadServer):
    def test_overview_performance(self):
        output = os.environ.get("PROCOLLAB_PERF_OUTPUT")
        perf.require(bool(output), "Set PROCOLLAB_PERF_OUTPUT to a JSON report path")
        workload = os.environ.get("PROCOLLAB_PERF_WORKLOAD")
        perf.require(workload in {"no-export", "queued-xlsx"}, "Expected no-export or queued-xlsx workload")
        self.with_exports = workload == "queued-xlsx"
        variant = os.environ.get("PROCOLLAB_PERF_VARIANT")
        perf.require(variant in {"baseline", "candidate"}, "Expected baseline or candidate analytics variant")
        output_path = Path(output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        self.clock_offset = time() - perf_counter()
        self.report = {
            "schema_version": 1,
            "surface": "legacy_production",
            "workload": workload,
            "variant": variant,
            "order": os.environ["PROCOLLAB_PERF_ORDER"],
            "checkout_sha": os.environ["GITHUB_SHA"],
            "analytics_source_sha": os.environ["PROCOLLAB_PERF_SOURCE_SHA"],
            "analytics_source_blob": os.environ["PROCOLLAB_PERF_SOURCE_BLOB"],
            "run_number": os.environ["PROCOLLAB_PERF_SEQUENCE"],
            "profile": "pressure",
            "legacy_adaptations": [
                "Overview uses project-analytics",
                "Participant list uses newest-first identity rows",
                "External signup immediately creates an active account and registration",
                "Case and assignment counts are seeded without expert case scopes",
            ],
            "signup_semantics": "legacy_external_registration_with_immediate_activation",
            "mail_delivery": "mocked_task_publish",
            "mixed_export_clients": 2 if self.with_exports else 0,
            "writer_clients": WRITER_CLIENTS,
            "heavy_export_writer_limit": 1 if self.with_exports else None,
            "queued_poll_interval_seconds": POLL_INTERVAL_SECONDS if self.with_exports else None,
            "http_socket_timeout_seconds": perf.HTTP_TIMEOUT_SECONDS,
            "start_barrier_timeout_seconds": BARRIER_TIMEOUT_SECONDS,
            "fixture": {},
            "phases": [],
            "verification": {},
            "errors": [],
        }
        try:
            self.email_task = self.enterContext(patch("partner_programs.services.registration.send_email.delay"))
            cache.clear()
            self.fixture = ProgramFixture(PRESSURE)
            self.report["fixture"] = self.fixture.summary()
            self.manager_token = str(AccessToken.for_user(self.fixture.manager))
            self.expected_participants = self.participant_values(self.fixture.registrations)
            self.expected_registration_order = self.registration_order(self.fixture.registrations)
            self.seeded_page_emails = sorted(
                self.expected_registration_order,
                key=self.expected_registration_order.__getitem__,
                reverse=True,
            )[: perf.PAGE_SIZE]
            if self.with_exports:
                self.start_export_worker(output_path.with_suffix(".celery.log"))
            self.run_workload()
            failed = [phase["name"] for phase in self.report["phases"] if phase["errors"]]
            perf.require(not failed, f"Failed HTTP phases: {', '.join(failed)}")
        except Exception as error:
            self.report["errors"].append(perf.error_name(error))
            raise
        finally:
            output_path.write_text(
                json.dumps(self.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

    def start_export_worker(self, log_path):
        from partner_programs.tasks import generate_participant_export

        media_root = Path(settings.MEDIA_ROOT)
        ready_path = media_root / "worker-ready"
        log = self.enterContext(log_path.open("w", encoding="utf-8"))
        process = subprocess.Popen(
            [sys.executable, "-m", "tools.performance.export_queue_worker", str(media_root), str(ready_path)],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(self.stop_worker, process)
        deadline = perf_counter() + WORKER_READY_TIMEOUT_SECONDS
        while not ready_path.exists():
            perf.require(process.poll() is None, "Export Celery worker exited before readiness")
            perf.require(perf_counter() < deadline, "Export Celery worker readiness timed out")
            sleep(0.1)

        publisher = Celery(
            "participant-export-perf", broker=worker.BROKER, backend="cache+memory://", set_as_current=False,
        )
        queue = worker.queue_name()
        publisher.conf.task_default_queue = queue
        self.addCleanup(publisher.close)

        def send_export(args=None, kwargs=None, **options):
            options["queue"] = queue
            return publisher.send_task(generate_participant_export.name, args, kwargs, **options)

        # Only the export task publishes to the isolated Redis broker. Registration mail
        # publishes are intercepted separately and verified against saved registrations.
        self.enterContext(patch.object(generate_participant_export, "apply_async", side_effect=send_export))
        self.report["queue_worker"] = {
            "pool": "prefork",
            "concurrency": 2,
            "broker": "Redis loopback",
            "storage": "test PostgreSQL binary column",
        }

    @staticmethod
    def stop_worker(process):
        if process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    def run_workload(self):
        root = f"/programs/{self.fixture.program.pk}/"
        overview = Operation(OVERVIEW, self.request(root + "project-analytics/"))
        participants = Operation(
            PARTICIPANTS,
            self.request(
                root + "management/participants/",
                query={"limit": perf.PAGE_SIZE, "search": ""},
            ),
        )
        # The second identity is seeded in both workloads. The queue deduplicates
        # active jobs from the same organizer, so the two XLSX clients use distinct tokens.
        second_manager = build_users([synthetic_user("perf-organizer-secondary")])[0]
        self.fixture.program.managers.add(second_manager)
        export_clients = []
        if self.with_exports:
            export_tokens = [self.manager_token, str(AccessToken.for_user(second_manager))]
            export_route = root + "management/participants/export-jobs/"
            export_clients = [
                (Operation(ACCEPT, self.request(export_route, token=token, payload={"query": {"search": ""}})),)
                for token in export_tokens
            ]
        overview_clients = [(overview,) * 2] * 8
        participants_clients = [(participants,) * 2] * 8
        writers = self.writer_clients()
        self.report["verification"]["overview_before_writes"] = self.capture_overview_counters(overview, root)
        self.run_phase("mixed", overview_clients + participants_clients + writers + export_clients)
        self.check_persistence()
        self.run_phase("post_write", [(overview,), (participants,)], enrolled=set(self.new_registration_data))

    def capture_overview_counters(self, operation, root):
        row = self.observe(operation)
        error = self.validate_observation(row, [], frozenset())
        perf.require(error is None, error)
        data = json.loads(row.response.body)
        attention = data["attention"]
        delayed = attention["delayed_experts"]
        request = self.request(root + "project-analytics/participants-without-team/", query={"limit": perf.PAGE_SIZE})
        drilldown = perf.fetch(request, self.server_thread.port)
        perf.require(drilldown.status == 200 and drilldown.content_type == "application/json",
                     "Participants without a team did not return HTTP 200 JSON")
        page = json.loads(drilldown.body)
        count = page["count"]
        perf.require(count == attention["participants_without_team"], "Overview and drill-down team counts differ")
        user_ids = [row["user_id"] for row in page["results"]]
        perf.require(len(user_ids) == perf.PAGE_SIZE and len(set(user_ids)) == len(user_ids),
                     "Participants without a team returned an invalid first page")
        # Keep public aggregates only. Sort buckets by name, exclude expert
        # identities and elapsed time, and combine the activity days to compare
        # across runners and local midnight.
        summary = data["summary"]
        for key in ("regions", "participant_regions"):
            summary[key]["items"].sort(key=lambda region: region["name"])
        cases = data["cases"]
        cases["items"].sort(key=lambda case: case["name"])
        return {
            "summary": summary,
            "participant_funnel": data["participant_funnel"],
            "solution_funnel": data["solution_funnel"],
            "evaluation_status": data["evaluation_status"],
            "attention": {
                **attention,
                "delayed_experts": delayed["total"],
            },
            "participants_without_team_page": {
                "count": count,
                "ordered_ids_sha256": sha256(json.dumps(user_ids).encode()).hexdigest(),
            },
            "activity": {
                key: sum(day[key] for day in data["activity"])
                for key in ("registrations", "submitted_solutions")
            },
            "cases": cases,
        }

    def writer_clients(self):
        root = f"/programs/{self.fixture.program.pk}/"
        self.new_registration_data = {}
        self.signup_passwords = {}
        clients = [[] for _ in range(WRITER_CLIENTS)]
        for index, user in enumerate(self.fixture.enrollees):
            data = {FIELD_ID: ANSWERS[index % len(ANSWERS)]}
            self.new_registration_data[user.email] = data
            request = self.request(root + "register/", token=str(AccessToken.for_user(user)), payload=data)
            clients[index % len(clients)].append(Operation(ENROLLMENT, request, user.email))

        for index, client in enumerate(clients[:2]):
            email = f"perf-mixed-signup-{index}@example.test"
            data = {FIELD_ID: ANSWERS[index], "email": email, "birthday": "01-01-2000"}
            self.new_registration_data[email] = data
            password = "benchmark-river-park-837"
            self.signup_passwords[email] = password
            request = self.request(
                root + "register_new/",
                token="",
                payload={
                    **data,
                    "first_name": "Мария",
                    "last_name": "Иванова",
                    "password": password,
                },
            )
            client.append(Operation(SIGNUP, request, email))
        return clients

    def observe(self, operation):
        start = perf_counter()
        response = perf.fetch(operation.request, self.server_thread.port)
        return Observation(operation, response, start, perf_counter())

    def run_export(self, operation):
        attempt = ExportAttempt(perf_counter())

        def fetch(request_operation):
            row = self.observe(request_operation)
            attempt.observations.append(row)
            perf.require(not row.response.transport_error, row.response.transport_error)
            perf.require(
                row.response.status == EXPECTED_STATUS[request_operation.scenario], f"HTTP {row.response.status}"
            )
            return row

        def export_state(row):
            perf.require(row.response.content_type == "application/json", "Unexpected export JSON media type")
            data = json.loads(row.response.body)
            state = data["status"]
            perf.require(state in EXPORT_STATUSES, "Unexpected export job status")
            attempt.states.append(state)
            return UUID(data["id"]), state

        try:
            row = fetch(operation)
            attempt.job_id, state = export_state(row)
            perf.require(state == "queued", "Export POST did not return queued status")
            url = f"{operation.request.path}{attempt.job_id}/"
            poll = Operation(POLL, self.request(url, token=operation.request.token))
            deadline = attempt.start + EXPORT_TIMEOUT_SECONDS
            while state == "queued":
                perf.require(perf_counter() < deadline, "Timed out waiting for queued export")
                sleep(POLL_INTERVAL_SECONDS)
                job_id, state = export_state(fetch(poll))
                perf.require(job_id == attempt.job_id, "Polling returned an unexpected export job")
            perf.require(state == "ready", f"Export reached {state} instead of ready")
            download = Operation(DOWNLOAD, self.request(url + "download/", token=operation.request.token))
            attempt.workbook = fetch(download)
        except Exception as error:
            attempt.error = perf.error_name(error)
        return attempt

    def run_phase(self, name, clients, *, enrolled=frozenset()):
        barrier = Barrier(len(clients), timeout=BARRIER_TIMEOUT_SECONDS)

        def run_client(operations):
            barrier.wait()
            if operations[0].scenario == ACCEPT:
                attempt = self.run_export(operations[0])
                return attempt.observations, attempt
            return [self.observe(operation) for operation in operations], None

        with ThreadPoolExecutor(max_workers=len(clients)) as executor:
            results = list(executor.map(run_client, clients))

        observations = [row for rows, _ in results for row in rows]
        first_requests = [rows[0] for rows, _ in results if rows]
        exports = [attempt for _, attempt in results if attempt is not None]
        start = min(row.start for row in observations)
        elapsed = max(row.end for row in observations) - start
        events = sorted(
            event for row in observations for event in ((row.start, 1), (row.end, -1))
        )
        groups = defaultdict(list)
        for row in observations:
            groups[row.operation.scenario].append(row)

        started_clients = Counter(client[0].scenario for client in clients)
        planned_samples = Counter(operation.scenario for client in clients for operation in client)
        enrollment_rows = groups[ENROLLMENT]
        write_rows = enrollment_rows + groups[SIGNUP]
        if write_rows:
            self.capture_new_registrations()
        phase_errors = Counter()
        scenarios = []
        for scenario, rows in groups.items():
            if not rows:
                continue
            errors = Counter(
                error
                for row in rows
                if (error := self.validate_observation(row, write_rows, enrolled)) is not None
            )
            phase_errors.update(errors)
            scenarios.append(
                {
                    "name": scenario,
                    "starting_clients": started_clients[scenario],
                    "planned_samples": planned_samples.get(scenario),
                    "expected_status": EXPECTED_STATUS[scenario],
                    "request_window_seconds": {
                        "first_start": min(row.start for row in rows) - start,
                        "last_end": max(row.end for row in rows) - start,
                    },
                    **summarize(rows, errors),
                }
            )
        phase = {
            "name": name,
            "starting_clients": len(clients),
            "peak_in_flight_requests": max(accumulate(change for _, change in events)),
            "initial_start_spread_ms": (max(row.start for row in first_requests) - start) * 1000,
            "wall_seconds": elapsed,
            "requests_per_second": len(observations) / elapsed,
            "scenarios": scenarios,
        }
        if exports:
            self.check_exports(phase, phase_errors, exports, write_rows, enrolled, groups[OVERVIEW], start)
        if write_rows:
            phase["authenticated_enrollment_overlap"] = {}
            for scenario in (OVERVIEW, PARTICIPANTS, ACCEPT, SIGNUP):
                if not groups[scenario]:
                    continue
                overlaps = [overlap_seconds(row, write) for row in groups[scenario] for write in enrollment_rows]
                phase["authenticated_enrollment_overlap"][scenario] = {
                    "overlapping_pairs": sum(value > 0 for value in overlaps),
                    "longest_overlap_seconds": max(overlaps, default=0),
                }
                if scenario != SIGNUP and not any(overlaps):
                    phase_errors[f"No HTTP overlap between {scenario} and enrollment"] += 1
        phase.update(summarize(observations, phase_errors))
        self.report["phases"].append(phase)

    @staticmethod
    def enrollment_bounds(start, end, write_rows, enrolled):
        # A commit may precede its HTTP response. A read can see any subset of
        # overlapping enrollments plus all commits already acknowledged.
        required = enrolled | {
            write.operation.email
            for write in write_rows
            if write.response.status == EXPECTED_STATUS[write.operation.scenario] and write.end <= start
        }
        allowed = enrolled | {
            write.operation.email for write in write_rows if write.start < end
        }
        return required, allowed

    def validate_observation(self, row, write_rows, enrolled):
        scenario = row.operation.scenario
        response = row.response
        if response.transport_error:
            return response.transport_error
        if response.status != EXPECTED_STATUS[scenario]:
            return f"HTTP {response.status}"
        if scenario in {ACCEPT, POLL, DOWNLOAD}:
            return None
        if scenario in {ENROLLMENT, SIGNUP}:
            return "Unexpected registration response body" if response.body else None
        required, allowed = self.enrollment_bounds(row.start, row.end, write_rows, enrolled)
        return perf.validated(
            response,
            perf.json_response(lambda data: self.check_json(row.operation, data, required, allowed)),
        )

    def check_exports(self, phase, errors, exports, write_rows, enrolled, overview_rows, phase_start):
        job_ids = {attempt.job_id for attempt in exports if attempt.job_id is not None}
        jobs = ParticipantExportJob.objects.only("status", "started_at", "completed_at").in_bulk(job_ids)
        if len(jobs) != len(exports):
            errors["Expected a distinct persisted job for each export attempt"] += 1
        export_started = min(attempt.start for attempt in exports)
        windows = []
        files = []
        report = phase["exports"] = {
            "planned_files": len(exports),
            "files": files,
            "validation_after_http_traffic": True,
        }
        for attempt in exports:
            result = {
                "observed_states": attempt.states,
                "job_id": str(attempt.job_id) if attempt.job_id else None,
                "error": attempt.error,
            }
            files.append(result)
            if attempt.observations:
                result["acceptance_ms"] = attempt.observations[0].response.elapsed_ms
            if attempt.error:
                errors[attempt.error] += 1
                continue
            workbook = attempt.workbook
            result["through_download_seconds"] = workbook.end - attempt.start
            result["download_bytes"] = len(workbook.response.body)
            job = jobs.get(attempt.job_id)
            if not (job and job.status == "ready" and job.started_at and job.completed_at):
                result["error"] = "Missing worker interval on the ready export job"
                errors[result["error"]] += 1
                continue
            start = job.started_at.timestamp() - self.clock_offset
            end = job.completed_at.timestamp() - self.clock_offset
            if not attempt.start <= start < end <= workbook.end:
                result["error"] = "Export worker interval outside the client request window"
                errors[result["error"]] += 1
                continue

            window = ExportWindow(start, end)
            windows.append(window)
            result["export_window_seconds"] = {"start": start - phase_start, "end": end - phase_start}
            result["overview_overlap_count"] = sum(overlap_seconds(window, row) > 0 for row in overview_rows)
            result["enrollment_overlap_count"] = sum(overlap_seconds(window, row) > 0 for row in write_rows)
            required, allowed = self.enrollment_bounds(start, end, write_rows, enrolled)
            validation_started = perf_counter()
            try:
                result["verified_rows"] = self.check_snapshot_workbook(workbook.response, required, allowed)
            except Exception as error:
                result["error"] = perf.error_name(error)
                errors[result["error"]] += 1
            validation_ended = perf_counter()
            result["validation_seconds"] = validation_ended - validation_started
            result["through_validation_seconds"] = validation_ended - attempt.start

        downloaded = [attempt.workbook.end for attempt in exports if attempt.workbook is not None]
        verified = sum("verified_rows" in result for result in files)
        report["verified_files"] = verified
        report["all_downloaded_seconds"] = (
            max(downloaded) - export_started if len(downloaded) == len(exports) else None
        )
        report["all_validated_seconds"] = perf_counter() - export_started if verified == len(exports) else None
        report["window_kind"] = "worker_started_to_completed"
        events = sorted(event for window in windows for event in ((window.start, 1), (window.end, -1)))
        report["peak_overlapping_export_windows"] = max(accumulate(delta for _, delta in events), default=0)
        report["overview_requests_overlapping_export"] = sum(
            any(overlap_seconds(row, window) for window in windows) for row in overview_rows
        )
        if report["peak_overlapping_export_windows"] > 1:
            errors["Multiple background workbook writers overlapped"] += 1
        if overview_rows and not report["overview_requests_overlapping_export"]:
            errors["No overlap between Overview requests and export windows"] += 1

    def check_json(self, operation, data, required, allowed):
        fixture = self.fixture
        scenario = operation.scenario
        minimum = fixture.scale.participants + len(required)
        maximum = fixture.scale.participants + len(allowed)
        if scenario == OVERVIEW:
            summary = data["summary"]
            funnel = data["participant_funnel"]
            perf.require(
                minimum <= summary["participants"]["total"] <= maximum,
                "Overview participant count outside snapshot bounds",
            )
            perf.require(summary["projects"]["total"] == fixture.scale.projects, "Wrong project total")
            perf.require(summary["experts"]["total"] == fixture.scale.experts, "Wrong expert total")
            perf.require(funnel["with_team"] == fixture.scale.projects * 3, "Wrong team member count")
            perf.require(
                funnel["submitted_project_creators"] == fixture.submitted_count,
                "Wrong submitted project creator count",
            )
        else:
            # The count and page are separate queries. Each may see a different
            # subset of writes completed while the HTTP request was in flight.
            perf.require(minimum <= data["count"] <= maximum, "List count outside snapshot bounds")
            rows = data["results"]
            perf.require(len(rows) == perf.PAGE_SIZE, "Unexpected participant page length")
            emails = [row["email"] for row in rows]
            new_emails = set(emails) - fixture.answers_by_email.keys()
            perf.require(required <= new_emails <= allowed, "Participant page outside registration bounds")
            page = sorted(
                (*self.seeded_page_emails, *new_emails),
                key=self.expected_registration_order.__getitem__,
                reverse=True,
            )[: perf.PAGE_SIZE]
            perf.require(emails == page, "Wrong participant page")
            for row in rows:
                _, registration_id = self.expected_registration_order[row["email"]]
                expected_name = self.expected_participants[row["email"]][0]
                perf.require(row["id"] == registration_id and row["full_name"] == expected_name, "Wrong list row")

    def capture_new_registrations(self):
        new_profiles = list(
            PartnerProgramUserProfile.objects.filter(
                partner_program=self.fixture.program, user__email__in=self.new_registration_data
            ).select_related("user")
        )
        self.expected_participants.update(self.participant_values(new_profiles))
        self.expected_registration_order.update(self.registration_order(new_profiles))

    @staticmethod
    def registration_order(profiles):
        return {profile.user.email: (profile.datetime_created, profile.pk) for profile in profiles}

    @staticmethod
    def participant_values(profiles):
        return {
            profile.user.email: (
                " ".join(filter(None, (profile.user.first_name, profile.user.last_name, profile.user.patronymic))),
                profile.user.city or profile.user.region or "—",
                profile.datetime_created,
                profile.user.last_activity,
            )
            for profile in profiles
        }

    @staticmethod
    def check_excel_date(actual, expected):
        if expected is None:
            perf.require(actual == "—", "Missing XLSX date placeholder")
        else:
            local = expected.astimezone(MOSCOW).replace(tzinfo=None)
            perf.require(isinstance(actual, datetime), "Excel date is not a datetime cell")
            perf.require(abs(actual - local) <= timedelta(milliseconds=1), "Incorrect Moscow Excel date")

    def check_snapshot_workbook(self, response, required, allowed):
        perf.check_xlsx_headers(response)
        workbook = load_workbook(BytesIO(response.body), read_only=True)
        try:
            perf.require(workbook.sheetnames == ["Участники", "Анкеты"], "Unexpected XLSX sheets")
            participants = workbook["Участники"].values
            answers = workbook["Анкеты"].values
            perf.require(
                next(participants) == (
                    "№", "Участник", "Почта", "Регион", "Дата регистрации (МСК)", "Последняя активность (МСК)"
                ),
                "Unexpected XLSX participant header",
            )
            perf.require(
                next(answers) == ("Участник", "Почта", "Поле анкеты", "Ответ"),
                "Unexpected XLSX answer header",
            )
            emails = Counter()
            previous_order = None
            for expected_number, row in enumerate(participants, start=1):
                number, name, email, region, registered, active = row
                perf.require(isinstance(number, int) and number == expected_number, "Incorrect XLSX row number")
                perf.require(email in self.expected_participants, "Unknown XLSX participant")
                order = self.expected_registration_order[email]
                perf.require(previous_order is None or order < previous_order, "Incorrect XLSX participant order")
                previous_order = order
                expected_name, expected_region, expected_registered, expected_active = self.expected_participants[email]
                perf.require((name, region) == (expected_name, expected_region), "Incorrect XLSX participant details")
                self.check_excel_date(registered, expected_registered)
                self.check_excel_date(active, expected_active)
                emails[email] += 1

            seeded_answers = self.fixture.answers_by_email
            new_emails = emails.keys() - seeded_answers.keys()
            perf.require(required <= new_emails <= allowed, "XLSX snapshot outside enrollment bounds")
            expected = {
                **seeded_answers,
                **{email: self.new_answer_rows(email) for email in new_emails},
            }
            perf.require(emails == Counter(expected.keys()), "XLSX lost or duplicated a participant")
            answer_rows = Counter(tuple(row) for row in answers)
            perf.require(
                answer_rows == Counter(
                    (self.expected_participants[email][0], email, *answer)
                    for email, rows in expected.items()
                    for answer in rows
                ),
                "XLSX changed a saved answer, removed field key or participant name",
            )
            return {"participants": sum(emails.values()), "answers": sum(answer_rows.values())}
        finally:
            workbook.close()

    def new_answer_rows(self, email):
        return [
            (FIELD_LABEL if key == FIELD_ID else key, value)
            for key, value in self.new_registration_data[email].items()
        ]

    def check_persistence(self):
        fixture = self.fixture
        profiles = PartnerProgramUserProfile.objects.filter(partner_program=fixture.program)
        final_count = profiles.count()
        self.report["verification"]["registrations"] = {
            "before": fixture.scale.participants,
            "after": final_count,
            "growth": final_count - fixture.scale.participants,
        }
        perf.require(
            final_count == fixture.scale.participants + len(self.new_registration_data),
            "Unexpected registration growth",
        )
        enrolled = list(profiles.filter(user__email__in=self.new_registration_data).select_related("user"))
        perf.require(
            Counter(row.user.email for row in enrolled) == Counter(self.new_registration_data.keys()),
            "Expected one registration per newly enrolled account",
        )
        perf.require(
            all(row.partner_program_data == self.new_registration_data[row.user.email] for row in enrolled),
            "Registration lost its saved answers",
        )
        signups = [row for row in enrolled if row.user.email in self.signup_passwords]
        perf.require(
            all(
                row.user.is_active
                and row.user.onboarding_stage is None
                and row.user.check_password(self.signup_passwords[row.user.email])
                for row in signups
            ),
            "Generated external signup did not create an active account with the submitted password",
        )
        perf.require(
            Counter(
                (call.args[0]["user_id"], call.args[0]["program_id"])
                for call in self.email_task.call_args_list
            ) == Counter((row.user_id, fixture.program.pk) for row in enrolled),
            "Unexpected registration mail task recipients",
        )
        perf.require(not getattr(mail, "outbox", []), "Benchmark sent unexpected local email")
        self.report["verification"].update(
            authenticated_enrollments=len(enrolled) - len(signups),
            active_external_signups=len(signups),
            signup_password_hasher="BCryptSHA256",
            mocked_registration_mail_tasks=self.email_task.call_count,
        )
