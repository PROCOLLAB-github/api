"""Manual, one-time Dev evaluation on synthetic data. Only the provider ledger survives."""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from time import monotonic
from uuid import NAMESPACE_URL, uuid4, uuid5


def emit(kind, **values):
    # Only bounded evaluation fields. Never print HTTP payloads, signed contexts or headers.
    record = json.dumps(values, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    sys.stdout.write(f"REPORT_EVAL_{kind} {record}\n")
    sys.stdout.flush()


def require(condition):
    if not condition:
        raise RuntimeError("Report evaluation guard failed")


CAP = 27_000_000
REGRESSIONS = (33, 41, 43, 84)
PILOT_LIMIT = 3_500_000
PILOT = [
    (201, ("Собери таблицу числа участников с заполненным городом, отдельно для каждого города.", None)),
    (202, ("В этой таблице оставь только тех, кто уже с командой.", 201)),
    (203, ("Среди участников из Москвы или Казани какой процент пока без команды? Итог нужен в Excel.", None)),
    (204, ("Для отчета за четвертый квартал 2025 года мне нужен итог регистраций в Excel.", None)),
    (205, ("Сколько сдач с неизвестным первоначальным кейсом было за 2025 год?", None)),
]


def corpus():
    previous_suite = json.loads(Path("scripts/report_questions_dev.json").read_text(encoding="utf-8"))
    questions = json.loads(Path("scripts/report_questions_dec26.json").read_text(encoding="utf-8"))
    require(len(questions) == 100 and len({row[0].strip().casefold() for row in questions}) == 100)
    require(not {q.strip().casefold() for q, _ in previous_suite} & {q.strip().casefold() for q, _ in questions})
    questions.extend(previous_suite[i - 1] for i in REGRESSIONS)
    for i, (text, previous) in enumerate(questions, 1):
        require((previous is None or 0 < previous == i - 1) and 0 < len(text) <= 400)
        if (i - 1) % 25 == 0 or i > 100:
            require(previous is None)
    return questions


def key(index):
    return uuid5(NAMESPACE_URL, f"procollab-dev/assistant-evaluation/2026-12-26/{index}")


def proposal(data, question):
    """Keep structured labels and verbatim evidence only, even on a bad model response."""
    from partner_programs.services.report_intent import MODEL_CONDITION, MODEL_FIELDS

    def choice(value, options):
        return value if value in options else "?"

    def quote(value):
        return value if isinstance(value, str) and value in question else "?"

    if not isinstance(data, dict):
        return {"invalid": True}
    result = {
        k: choice(data.get(k), MODEL_FIELDS[k]["enum"]) for k in ("intent", "metric", "measure", "base", "boundary")
    }
    groups = data.get("group_by")
    conditions = data.get("conditions")
    result["period"] = quote(data.get("period"))
    result["group_by"] = [
        choice(item, MODEL_FIELDS["group_by"]["items"]["enum"]) for item in groups[:4]
    ] if isinstance(groups, list) else None
    result["conditions"] = [
        [
            choice(item.get("field"), MODEL_CONDITION["field"]["enum"]),
            choice(item.get("operation"), MODEL_CONDITION["operation"]["enum"]),
            [quote(word) for word in item["text"][:8]],
            choice(item.get("scope"), MODEL_CONDITION["scope"]["enum"]),
        ] for item in conditions[:6]
        if isinstance(item, dict) and isinstance(item.get("text"), list)
    ] if isinstance(conditions, list) else None
    return result


def consume(index, path, infer, message, previous, trace):
    """Use a separate autocommit connection for charges, outside the fixture rollback."""
    from django.db import connection
    from report_assistant import provider
    from report_assistant.errors import InvalidProposal, ReportError
    from report_assistant.models import ReportAttempt

    require(connection.get_autocommit() and provider.ai_enabled())
    cap = provider._limit()
    require(cap == CAP)
    meter, created = ReportAttempt.objects.get_or_create(
        id=key(index), defaults={"kind": "qa", "source": "qa", "scenario": key(0)},
    )
    require(created)
    trace["path"] = path
    started = monotonic()
    try:
        raw = infer(meter, message, previous)
        trace["proposal"] = proposal(raw, message)
        return raw
    except ReportError as error:
        trace["failure"] = error.status
        raise
    except InvalidProposal:
        trace["failure"] = "schema"
        raise
    finally:
        meter.elapsed_ms = int((monotonic() - started) * 1000)
        meter.save()
        trace.update(
            input=meter.input_tokens, output=meter.output_tokens, cost=meter.cost_microrub,
            uncertain=meter.cost_uncertain, model_ms=meter.elapsed_ms,
        )


def state(context):
    from django.core import signing
    from report_assistant.service import SALT

    return signing.loads(context, salt=SALT).get("state", {}) if context else {}


def actual(data, code):
    result = {"http": code, "kind": data.get("kind", "error")}
    if result["kind"] == "clarify":
        result["question"] = str(data.get("message", ""))[:240]
    for name in ("reason", "slot", "choices"):
        if data.get(name):
            result[name] = data[name]
    if data.get("report"):
        report = data["report"]
        plan = state(data["context"])
        result.update({k: plan[k] for k in ("metric", "group_by", "filters", "subset", "start", "end")})
        result.update({k: report[k] for k in ("total", "share", "base_total", "presentation")})
        if plan["group_by"]:
            result["num_rows"] = len(report["rows"])
            result["groups"] = [row for row in report["rows"] if row[1] or plan["group_by"] != "day"][:10]
    return result


def check_excel(client, path, report, options):
    from io import BytesIO
    from math import isclose
    from openpyxl import load_workbook

    response = client.get(path + report["id"] + "/excel/", **options)
    if response.status_code != 200:
        return False
    book = load_workbook(BytesIO(response.content), read_only=True)
    try:
        rows = list(book.active.values)
        start = 7 if report["share_requested"] else 6
        last = start + len(report["rows"])
        if rows[last][:2] != ("Итого", report["total"]):
            return False
        if [list(r[:2]) for r in rows[start:last]] != [r[:2] for r in report["rows"]]:
            return False
        base = report.get("base_total")
        return not report["share_requested"] or all(
            isclose(r[2], r[1] / base) if base else r[2] is None for r in rows[start:last + 1]
        )
    finally:
        book.close()


def evaluate(client, url, rows, pool, infer, *, probe=True):
    from report_assistant import provider
    from report_assistant.errors import InvalidProposal, ReportError

    context = None
    options = {"secure": True, "HTTP_HOST": "dev.procollab.ru"}
    for index, (question, previous) in rows:
        trace = {}

        def traced(attempt, message, previous_plan):
            # Service calls the original provider with its normalized message and state.
            # No replacement answer, retry or change to the model prompt.
            require(not trace)
            return pool.submit(consume, index, "chat", infer, message, previous_plan, trace).result()

        started = monotonic()
        provider.infer_v2 = traced
        try:
            response = client.post(url, {"message": question, "context": context}, format="json", **options)
        finally:
            provider.infer_v2 = infer
        elapsed = int((monotonic() - started) * 1000)
        data = response.data
        answer = actual(data, response.status_code)
        if data.get("report"):
            answer["excel"] = check_excel(client, url, data["report"], options)
        if probe and not trace:
            # Only the fixed synthetic corpus is eligible. Observe Alice separately
            # after scoring the API response. Never use this plan in the dialogue.
            try:
                pool.submit(consume, index, "probe", infer, question, state(context), trace).result()
            except (ReportError, InvalidProposal):
                pass
        emit("ROW", id=index, prev=previous, ms=elapsed, answer=answer, ai=trace)
        if trace.get("failure") == 429:
            raise RuntimeError("Dev allowance exhausted")
        context = data.get("context")


def evaluate_batch(part):
    from django.conf import settings
    from django.db import connections, transaction
    from django.test import override_settings
    from django.utils import timezone
    from rest_framework.test import APIClient

    from partner_programs.models import PartnerProgram
    from partner_programs.tests.helpers import create_user
    from report_assistant import provider
    from report_assistant.calculations import MSK
    from report_assistant.models import MonthlySpend, ReportAttempt
    from report_assistant.tests.fixtures import control_program

    require(settings.REPORT_ASSISTANT_ENABLED and settings.REPORT_ASSISTANT_V2_ENABLED and provider.ai_enabled())
    require(provider._limit() == CAP)
    require((settings.REPORT_AI_INPUT_MICRORUB, settings.REPORT_AI_OUTPUT_MICRORUB) == (100, 200))
    if part == "pilot":
        items = PILOT
        indices = [index for index, _ in items]
        require(len(indices) == len(set(indices)) == 5)
        require(not ReportAttempt.objects.filter(pk__in=[key(i) for i in indices]).exists())
    else:
        questions = corpus()
        # Part 5 reruns only the four previous refusals, outside the new sample.
        boundaries = (1, 26, 51, 76, 101, 105)
        require(1 <= part < len(boundaries))
        indices = range(boundaries[part - 1], boundaries[part])
        require(questions[indices.start - 1][1] is None)
        items = [(i, questions[i - 1]) for i in indices]
    month = timezone.now().astimezone(MSK).date().replace(day=1)
    require(month.isoformat() == "2026-12-01")
    account = MonthlySpend.objects.get(month=month)
    # Existing ledger includes pre-test usage. The separate Dec 24 CI batch
    # is accounted for in the reduced server cap, never by resetting this ledger.
    require(account.spent_microrub >= 12_355_300)
    emit("START", part=part, spent=account.spent_microrub, reserved=account.reserved_microrub,
         cap=provider._limit())
    infer = provider.infer_v2
    if part == "pilot":
        # Only in this one-off process, lower the provider's atomic reservation ceiling.
        # The deployment settings and monthly ledger remain shared and unchanged.
        ceiling = min(CAP, account.spent_microrub + PILOT_LIMIT)
        original = infer

        def limited(attempt, message, previous):
            with override_settings(REPORT_AI_MONTHLY_RUB=Decimal(ceiling) / 10**6):
                return original(attempt, message, previous)

        infer = limited
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            for rows in dialogs(items):
                ids = [key(i) for i, _ in rows]
                if ReportAttempt.objects.filter(pk__in=ids).exists():
                    # A dialogue cannot be replayed safely after a partial run.
                    emit("SKIP", ids=[i for i, _ in rows])
                    continue
                with transaction.atomic():
                    suffix = uuid4().hex[:12]
                    actor = create_user(email=f"qa-{suffix}@example.invalid", password=None, is_active=True)
                    program, _ = control_program(prefix=suffix)
                    program.managers.add(actor)
                    client = APIClient()
                    client.force_authenticate(actor)
                    evaluate(client, f"/programs/{program.pk}/report-assistant/", rows, pool, infer,
                             probe=part != "pilot")
                    transaction.set_rollback(True)
                require(not PartnerProgram.objects.filter(pk=program.pk).exists())
        finally:
            pool.submit(connections.close_all).result()
    account.refresh_from_db()
    charged = ReportAttempt.objects.filter(pk__in=[key(i) for i in indices], source="qa").count()
    emit("END", part=part, calls=charged, spent=account.spent_microrub, reserved=account.reserved_microrub)
    require(charged <= len(indices) if part == "pilot" else charged == len(indices))
    require(account.spent_microrub + account.reserved_microrub <= provider._limit())


def dialogs(items):
    current = []
    for row in items:
        if current and row[1][1] is None:
            yield current
            current = []
        current.append(row)
    if current:
        yield current


if __name__ == "__main__":
    require(os.environ.get("VERIFY_PHASE") == "benchmark_report_assistant")
    parts = {f"alice-100-dec26-{i}": i for i in range(1, 6)}
    parts["alice-plan-dec28-pilot"] = "pilot"
    selected = os.environ.get("VERIFY_FIXTURE_KEY")
    require(selected in parts)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "procollab.settings")
    import django

    django.setup()
    evaluate_batch(parts[selected])
