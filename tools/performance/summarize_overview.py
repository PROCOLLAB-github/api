"""Compare the Overview workload on each GitHub Actions runner."""

import json
import os
from pathlib import Path

OVERVIEW = "management_analytics_overview"
PARTICIPANTS = "participants_list"
ENROLLMENT = "authenticated_enrollment"
SIGNUP = "new_account_signup"
ACCEPT = "participant_export_acceptance"
POLL = "participant_export_poll"
DOWNLOAD = "participant_export_download"


def read_run(path, sequence, variant, workload):
    if not path.is_file():
        return None
    report = json.loads(path.read_text(encoding="utf-8"))
    expected = {
        "order": os.environ["PROCOLLAB_PERF_ORDER"],
        "run_number": str(sequence),
        "variant": variant,
        "workload": workload,
        "checkout_sha": os.environ["GITHUB_SHA"],
        "analytics_source_sha": os.environ[f"PROCOLLAB_PERF_{variant.upper()}_SHA"],
    }
    for key, value in expected.items():
        if report[key] != value:
            raise ValueError(f"{path.name}: unexpected {key}")
    phase = next((phase for phase in report["phases"] if phase["name"] == "mixed"), {})
    report["mixed"] = phase
    report["scenarios"] = {row["name"]: row for row in phase.get("scenarios", [])}
    return report


def latency(report, scenario, rank):
    row = report["scenarios"].get(scenario, {})
    if rank == "median":
        return row.get("median_ms")
    return row.get("latency_ms", {}).get(rank)


def measure(value):
    return "--" if value is None else f"{value:.2f}"


def error_count(report):
    return sum(sum(row["errors"].values()) for row in report["phases"]) + len(report["errors"])


def table(headers, rows):
    return [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---", *(["---:"] * (len(headers) - 1))]) + " |",
        *("| " + " | ".join(row) + " |" for row in rows),
    ]


def mix_row(variant, report):
    if report is None:
        return [variant, *(["--"] * 9)]
    mixed = report["mixed"]
    return [
        variant,
        *(measure(latency(report, OVERVIEW, rank)) for rank in ("p50", "median", "p95")),
        *(measure(latency(report, scenario, "p95")) for scenario in (PARTICIPANTS, ENROLLMENT, SIGNUP)),
        str(mixed.get("peak_in_flight_requests", "--")),
        str(report["verification"].get("registrations", {}).get("growth", "--")),
        str(error_count(report)),
    ]


def exports_row(variant, report):
    if report is None:
        return [variant, *(["--"] * 9)]
    exports = report["mixed"].get("exports", {})
    return [
        variant,
        *(measure(latency(report, scenario, "p95")) for scenario in (ACCEPT, POLL, DOWNLOAD)),
        measure(exports.get("all_downloaded_seconds")),
        measure(exports.get("all_validated_seconds")),
        str(exports.get("verified_files", "--")),
        str(exports.get("overview_requests_overlapping_export", "--")),
        str(exports.get("peak_overlapping_export_windows", "--")),
        str(sum(file.get("enrollment_overlap_count", 0) for file in exports.get("files", []))),
    ]


def compare(workload, baseline, candidate):
    comparison = {
        "workload": workload,
        "overview_candidate_change_ms": None,
        "overview_counters_match": False,
        "counter_sections_different": [],
    }
    if baseline is None or candidate is None:
        return comparison
    key = "overview_before_writes"
    before = baseline["verification"].get(key)
    after = candidate["verification"].get(key)
    if before and after:
        sections = before.keys() | after.keys()
        comparison["counter_sections_different"] = sorted(
            name for name in sections if before.get(name) != after.get(name)
        )
        comparison["overview_counters_match"] = not comparison["counter_sections_different"]
    delta = {}
    for rank in ("p50", "median", "p95"):
        old = latency(baseline, OVERVIEW, rank)
        new = latency(candidate, OVERVIEW, rank)
        if old is not None and new is not None:
            delta[rank] = new - old
    comparison["overview_candidate_change_ms"] = delta or None
    return comparison


def validate_run(report, workload):
    if report is None:
        return ["Missing report"]
    errors = list(report["errors"])
    for phase in report["phases"]:
        errors.extend(f"{phase['name']} ({count}): {message}" for message, count in phase["errors"].items())
    expected_samples = {OVERVIEW: 16, PARTICIPANTS: 16, ENROLLMENT: 12, SIGNUP: 2}
    expected_clients = 22
    expected_fixture = {"participants": 25_000, "projects": 1_000}
    if any(report["fixture"].get(key) != value for key, value in expected_fixture.items()):
        errors.append("Unexpected fixture size")
    if workload == "queued-xlsx":
        expected_samples.update({ACCEPT: 2, DOWNLOAD: 2})
        expected_clients += 2
        exports = report["mixed"].get("exports", {})
        if exports.get("verified_files") != 2:
            errors.append("Expected two verified workbooks")
    elif {ACCEPT, POLL, DOWNLOAD}.intersection(report["scenarios"]) or "exports" in report["mixed"]:
        errors.append("Unexpected XLSX traffic in no-export workload")
    if report["mixed"].get("starting_clients") != expected_clients:
        errors.append("Unexpected count of HTTP clients")
    for scenario, count in expected_samples.items():
        if report["scenarios"].get(scenario, {}).get("samples") != count:
            errors.append(f"Expected {count} samples for {scenario}")
    if report["verification"].get("registrations", {}).get("growth") != 14:
        errors.append("Expected 14 saved registrations")
    return errors


def main():
    variants = ("baseline", "candidate")
    results = Path("perf-results")
    results.mkdir(exist_ok=True)
    order = os.environ["PROCOLLAB_PERF_ORDER"]
    sequence = os.environ["PROCOLLAB_PERF_RUNS"].split()
    runs = {}
    lines = [
        f"## Production Overview performance ({order})",
        "",
        f"Baseline {os.environ['PROCOLLAB_PERF_BASELINE_SHA']}",
        f"Candidate {os.environ['PROCOLLAB_PERF_CANDIDATE_SHA']}",
        "",
        "Execution order: " + " / ".join(sequence),
        "",
        "Each run seeds 25,000 participants and 1,000 projects in fresh loopback PostgreSQL. "
        "The mixed phase starts 22 clients for 16 Overview reads, 16 participant list reads, "
        "12 authenticated enrollments and two legacy external signups. "
        "The no-export workload has zero XLSX clients. The queued-XLSX workload adds exactly two clients, "
        "with distinct organizers, a real Celery worker on loopback Redis and polling every three seconds. "
        "Registration mail publishing is mocked. Workbook validation follows mixed HTTP traffic.",
    ]
    for index, key in enumerate(sequence, start=1):
        variant, workload = key.split(":")
        runs[variant, workload] = read_run(results / f"{variant}-{workload}.json", index, variant, workload)
    comparisons = []
    errors = []
    for workload in ("no-export", "queued-xlsx"):
        pair = [runs[variant, workload] for variant in variants]
        comparison = compare(workload, *pair)
        comparisons.append(comparison)
        lines.extend(["", f"### {workload}", ""])
        lines.extend(table(
            ["Version", "Overview p50 ms", "Overview median ms", "Overview p95 ms", "List p95 ms",
             "Enrollment p95 ms", "Signup p95 ms", "Peak HTTP", "New registrations", "Errors"],
            [mix_row(variant, report) for variant, report in zip(variants, pair)],
        ))
        if workload == "queued-xlsx":
            lines.append("")
            lines.extend(table(
                ["Version", "Queue POST p95 ms", "Poll p95 ms", "Download p95 ms", "All downloaded s",
                 "All validated s", "Verified files", "Overview reads during XLSX writing",
                 "Peak concurrent XLSX writes", "XLSX and registration overlaps"],
                [exports_row(variant, report) for variant, report in zip(variants, pair)],
            ))
        delta = comparison["overview_candidate_change_ms"] or {}
        lines.extend([
            "",
            "Candidate minus baseline for Overview "
            f"(milliseconds): p50 {measure(delta.get('p50'))}, "
            f"median {measure(delta.get('median'))}, p95 {measure(delta.get('p95'))}.",
        ])
        if comparison["overview_counters_match"]:
            lines.append("Overview counters and the first participants-without-team page match before registrations.")
        else:
            sections = ", ".join(comparison["counter_sections_different"]) or "missing counters"
            errors.append(f"{workload}: could not establish Overview counter parity ({sections})")
        for variant, report in zip(variants, pair):
            errors.extend(f"{variant}/{workload}: {error}" for error in validate_run(report, workload))

    if errors:
        lines.extend(["", "### Verification failures", "", *(f"- {error}" for error in errors)])
    lines.extend([
        "",
        "Per-scenario latencies and statuses, worker intervals and normalized counters are in artifacts.",
    ])
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write("\n".join(lines) + "\n")
    (results / "comparison.json").write_text(
        json.dumps({"order": order, "comparisons": comparisons, "verification_errors": errors}, indent=2) + "\n",
        encoding="utf-8",
    )
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
