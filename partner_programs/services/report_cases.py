"""First-submission case history for organizer reports."""

from datetime import datetime

from django.db.models import Case, Exists, F, OuterRef, Q, Subquery, When

from partner_programs.constants import PROGRAM_CASE_FIELD_NAME
from partner_programs.models import PartnerProgramProject
from partner_programs.solution_models import ProgramSolution, SolutionAdministrativeChange

from .report_catalog import UNKNOWN_ORIGINAL_CASE

NO_CASE_AT_SUBMISSION = "Без кейса при сдаче"


def _case_name(value):
    # A null stored name means unresolved. An empty string records confirmed absence.
    if value is None:
        return ""
    if isinstance(value, str):
        return value if value.strip() else ""
    return None


def project_snapshot_case(snapshot):
    fields = snapshot.get("fields") if isinstance(snapshot, dict) else None
    if not isinstance(fields, list) or any(
        not isinstance(field, dict) or not isinstance(field.get("name"), str)
        for field in fields
    ):
        return None
    cases = [field for field in fields if field["name"] == PROGRAM_CASE_FIELD_NAME]
    if not cases:
        return "" if all("value" in field for field in fields) else None
    if len(cases) != 1 or "value" not in cases[0]:
        return None
    return _case_name(cases[0]["value"])


def solution_snapshot_case(snapshot):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("form"), dict):
        return None
    fields = snapshot["form"].get("fields")
    answers = snapshot.get("answers")
    if not isinstance(fields, list) or not isinstance(answers, list):
        return None
    if any(
        not isinstance(field, dict)
        or not isinstance(field.get("purpose"), str)
        or type(field.get("id")) is not int
        for field in fields
    ) or any(
        not isinstance(answer, dict)
        or type(answer.get("field_id")) is not int
        or "value" not in answer
        for answer in answers
    ):
        return None
    cases = [field["id"] for field in fields if field["purpose"] == "case"]
    if not cases:
        field_ids = {field["id"] for field in fields}
        return "" if all(answer["field_id"] in field_ids for answer in answers) else None
    if len(cases) != 1:
        return None
    values = [answer["value"] for answer in answers if answer["field_id"] == cases[0]]
    return _case_name(values[0]) if len(values) == 1 else None


def _legacy_snapshot(model):
    if model is PartnerProgramProject:
        return F("submitted_form")
    first_change = SolutionAdministrativeChange.objects.filter(
        solution_id=OuterRef("pk"), action="change_case", was_submitted=True
    ).order_by("before_version", "pk")
    return Case(
        When(
            Exists(first_change),
            then=Subquery(first_change.values("before_snapshot")[:1]),
        ),
        default=F("submission_snapshot"),
    )


def legacy_case_snapshots(rows):
    """Project the first available historical source with one query per batch."""
    return rows.annotate(original_snapshot=_legacy_snapshot(rows.model)).values_list(
        "pk", "original_snapshot"
    )


def _report_labels(counts):
    labels = {None: UNKNOWN_ORIGINAL_CASE, "": NO_CASE_AT_SUBMISSION}
    used = set(counts) | set(labels.values())
    for name in (NO_CASE_AT_SUBMISSION, UNKNOWN_ORIGINAL_CASE):
        if name not in counts:
            continue
        base = f"Кейс «{name}»"
        label = base
        suffix = 2
        while label in used:
            label = f"{base} ({suffix})"
            suffix += 1
        labels[name] = label
        used.add(label)
    return {labels.get(name, name): count for name, count in counts.items()}


def submission_counts(
    program, start: datetime | None = None, end: datetime | None = None
) -> tuple[dict[str, int], int]:
    """Count work in the program's storage mode, with an inclusive/exclusive window."""
    case_field = Q(name=PROGRAM_CASE_FIELD_NAME)
    if program.solution_storage_mode == "solution":
        rows = ProgramSolution.objects.filter(program=program, status="submitted")
        date_field = "submitted_at"
        parse_snapshot = solution_snapshot_case
        case_field |= Q(purpose="case")
    else:
        rows = PartnerProgramProject.objects.filter(
            partner_program=program, submitted=True
        )
        date_field = "datetime_submitted"
        parse_snapshot = project_snapshot_case

    configured_case = program.fields.filter(case_field).first()
    counts = dict.fromkeys(
        configured_case.get_options_list() if configured_case else [], 0
    )
    counts.setdefault("", 0)
    counts.setdefault(None, 0)
    bounded = start is not None or end is not None
    bounds = Q()
    if start is not None:
        bounds &= Q(**{f"{date_field}__gte": start})
    if end is not None:
        bounds &= Q(**{f"{date_field}__lt": end})
    if bounded:
        rows = rows.filter(bounds | Q(**{f"{date_field}__isnull": True}))
    # Read persisted and historical values in one statement, including during backfill.
    cases = (
        rows.annotate(
            original_snapshot=Case(
                When(original_case_name__isnull=True, then=_legacy_snapshot(rows.model)),
            )
        )
        .order_by()
        .values_list("original_case_name", "original_snapshot", date_field)
    )
    without_date = 0
    for name, snapshot, submitted_at in cases.iterator(chunk_size=500):
        if bounded and submitted_at is None:
            without_date += 1
            continue
        if name is None:
            name = parse_snapshot(snapshot)
        counts[name] = counts.get(name, 0) + 1
    return _report_labels(counts), without_date
