"""Publish the paired GitHub runner's mixed results to the job summary."""

import json
import os
from pathlib import Path

SCENARIO_OVERVIEW = "management_analytics_overview"
SCENARIO_PARTICIPANTS = "participants_list"
SCENARIO_ACCEPTANCE = "participant_export_acceptance"
SCENARIO_ENROLLMENT = "authenticated_enrollment"
SCENARIO_SIGNUP = "new_account_signup"


def measure(value):
    return "—" if value is None else f"{value:.2f}"


def mixed_results(path):
    if not path.is_file():
        return None
    report = json.loads(path.read_text(encoding="utf-8"))
    phase = next((phase for phase in report["phases"] if phase["name"] == "mixed"), {})
    if not phase:
        return None
    scenarios = {scenario["name"]: scenario for scenario in phase["scenarios"]}

    def percentile(scenario, rank):
        return measure(scenarios.get(scenario, {}).get("latency_ms", {}).get(rank))

    exports = phase.get("exports", {})
    registrations = report["verification"].get("registrations", {})
    return [
        measure(scenarios.get(SCENARIO_OVERVIEW, {}).get("median_ms")),
        percentile(SCENARIO_OVERVIEW, "p95"),
        percentile(SCENARIO_PARTICIPANTS, "p95"),
        percentile(SCENARIO_ENROLLMENT, "p95"),
        percentile(SCENARIO_SIGNUP, "p95"),
        measure(scenarios.get(SCENARIO_ACCEPTANCE, {}).get("median_ms")),
        percentile(SCENARIO_ACCEPTANCE, "p95"),
        measure(exports.get("all_downloaded_seconds")),
        measure(exports.get("all_validated_seconds")),
        str(exports.get("verified_files", "—")),
        str(exports.get("overview_requests_overlapping_export", "—")),
        str(phase["peak_in_flight_requests"]),
        str(exports.get("peak_overlapping_export_windows", "—")),
        str(registrations.get("growth", "—")),
        str(sum(sum(row["errors"].values()) for row in report["phases"]) + len(report["errors"])),
    ]


def main():
    columns = [
        "Overview median ms", "Overview p95 ms", "List p95 ms", "Enrollment p95 ms",
        "Signup p95 ms", "Queue POST median ms", "Queue POST p95 ms",
        "All downloaded s", "All validated s", "Verified files",
        "Overlapping Overview requests", "Peak HTTP", "Peak export windows", "New registrations", "Errors",
    ]
    lines = [
        f'## Production legacy participant export comparison ({os.environ["PROCOLLAB_PERF_ORDER"]})',
        "",
        "| " + " | ".join(["Mode", *columns]) + " |",
        "| " + " | ".join(["---", *(["---:"] * len(columns))]) + " |",
    ]
    results = Path("perf-results")
    for mode in os.environ["PROCOLLAB_PERF_MODES"].split():
        row = mixed_results(results / f"mixed-{mode}.json")
        lines.append("| " + " | ".join([mode, *(row or ["—"] * len(columns))]) + " |")
    lines.extend(
        [
            "",
            "Both modes use the same production legacy registration query and XLSX renderer. "
            "The synchronous control runs through an Actions-only route. "
            "The queued route polls every three seconds. Queue collection GET measurements sit outside "
            "the mixed phase to preserve its client profile.",
            "",
            "Export windows use HTTP request times for sync and worker timestamps for queued. "
            "Workbook validation begins after all HTTP traffic for each phase.",
            "",
            "The mixed phase starts 24 clients for 16 Overview reads, 16 participant list reads, "
            "two exports, 12 authenticated enrollments and two legacy external signups. "
            "External signup creates an active account and registration immediately. "
            "The benchmark intercepts registration mail task publishing.",
            "",
        ]
    )
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write("\n".join(lines))


if __name__ == "__main__":
    main()
