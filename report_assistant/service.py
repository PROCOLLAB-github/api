"""The site and admin share all authorization, parsing, calculation and downloads."""

from datetime import datetime, timedelta
from functools import partial
from time import monotonic
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone

from partner_programs.models import PartnerProgram
from partner_programs.permissions import active_programs
from partner_programs.services import report_dialog, report_parser_v2
from partner_programs.services.report_catalog import new_plan
from partner_programs.services.report_output import split_output
from partner_programs.services.report_parser import parse_message

from . import provider
from .calculations import MSK, calculate
from .calculations_v2 import calculate_v2
from .errors import Clarification, InvalidProposal, ReportError
from .excel import excel_response
from .models import ReportAttempt, ReportResult

RESULT_TTL = timedelta(minutes=30)
CONTEXT_TTL = 12 * 3600
SALT = "report-assistant.context.v1"
EXPIRED = "Срок скачивания истек. Пересчитайте отчет, чтобы получить новый файл."
DENIED = "Нет доступа к отчетам этой программы."


def programs_for(user):
    if not (settings.REPORT_ASSISTANT_ENABLED and user.is_authenticated and user.is_active):
        return PartnerProgram.objects.none()
    return active_programs(PartnerProgram.objects.filter(managers=user)).order_by("name", "pk")


def program_list(user):
    return {
        "programs": list(programs_for(user).values("id", "name", "is_competitive")),
        "mode": "ai" if provider.ai_enabled() else "local",
    }


def require_program(user, pk):
    program = programs_for(user).filter(pk=pk).first()
    if not program:
        raise ReportError(DENIED, 403)
    return program


def _context(token, user, program, now):
    if not token:
        return {
            "uid": user.pk,
            "pid": program.pk,
            "scenario": str(uuid4()),
            "start_ms": int(now.timestamp() * 1000),
            "state": {},
            "ready": False,
        }
    if not isinstance(token, str) or len(token) > 4096:
        raise ReportError("Начните новый запрос.")
    try:
        ctx = signing.loads(token, salt=SALT, max_age=CONTEXT_TTL)
    except signing.BadSignature:
        raise ReportError("Диалог недоступен. Начните новый запрос.") from None
    if (ctx["uid"], ctx["pid"]) != (user.pk, program.pk):
        raise ReportError(DENIED, 403)
    return ctx


def _years(program, now):
    dates = [
        d.astimezone(MSK).year
        for d in (
            program.datetime_started,
            program.datetime_finished,
            program.datetime_registration_ends,
            program.datetime_project_submission_ends,
        )
        if d
    ]
    if not dates:
        return [now.year]
    return list(range(min(dates), max(dates) + 1))


def _validate(payload):
    if not isinstance(payload, dict) or set(payload) - {
        "message",
        "context",
        "request_id",
        "retry",
        "refresh",
    }:
        raise ReportError("Передайте только запрос к выбранной программе.")
    for key in ("retry", "refresh"):
        if key in payload and not isinstance(payload[key], bool):
            raise ReportError("Некорректные параметры запроса.")
    message = payload.get("message", "")
    if not isinstance(message, str) or len(message) > 600 or "\x00" in message:
        raise ReportError("Напишите запрос длиной до 600 символов.")
    if bool(message.strip()) == bool(payload.get("refresh")):
        raise ReportError("Введите запрос или выберите пересчет отчета.")
    return message.strip()


def _get_snapshot(user, program, pk):
    result = (
        ReportResult.objects.filter(pk=pk, manager=user, program=program).select_related("attempt").first()
    )
    if not result:
        raise ReportError("Результат недоступен.", 404)
    if result.expires_at <= timezone.now():
        raise ReportError(EXPIRED, 410)
    return result


def _attempt_id(user, program, request_id):
    if request_id is None:
        return uuid4()
    try:
        key = UUID(str(request_id))
    except ValueError:
        raise ReportError("Некорректный идентификатор запроса.") from None
    return uuid5(NAMESPACE_URL, f"report/{user.pk}/{program.pk}/{key}")


def _answer_v1(user, program, payload, ctx, now, attempt, message):
    if payload.get("refresh"):
        if not ctx["ready"]:
            raise ReportError("Сначала сформируйте отчет.")
        parsed = {"state": ctx["state"], "kind": "report", "message": "", "choices": []}
    else:
        parsed = parse_message(
            message,
            ctx["state"],
            today=now.date(),
            years=_years(program, now),
            infer=partial(provider.infer, attempt) if provider.ai_enabled() else None,
        )
    state = parsed.pop("state")
    attempt.metric = state.get("report") or ""
    if parsed["kind"] == "report":
        # The model round trip can take time. Recheck before accessing any records.
        program = require_program(user, program.pk)
        try:
            parsed["report"] = calculate(program, state, timezone.now(), attempt.pk)
            parsed["message"] = "Отчет готов."
        except Clarification as clarification:
            parsed.update(kind="clarify", message=str(clarification), choices=clarification.choices)
    require_program(user, program.pk)
    ctx.update(state=state, ready=parsed["kind"] == "report")
    parsed["context"] = signing.dumps(ctx, salt=SALT, compress=True) if state else None
    return parsed


def _metric(state):
    return state.get("metric") or state.get("report") or ""


def _upgrade(state):
    if not state or state.get("v") == 2:
        return state
    plan = new_plan(state["report"])
    group = state.get("group_by")
    group = {"case": "original_case", "none": None}.get(group, group)
    plan.update(start=state.get("start"), end=state.get("end"), group_by=group)
    for field in ("city", "team", "case"):
        if state.get(field):
            plan["filters"].append(["original_case" if field == "case" else field, "eq", state[field]])
    return plan


def _answer_v2(user, program, payload, ctx, now, attempt, message):
    previous = _upgrade(ctx["state"])
    message, as_file = split_output(message, previous)
    refresh = payload.get("refresh")
    if refresh:
        as_file = ctx.get("as_file", False)
    file_only = as_file and not message and not refresh
    if not refresh and ctx.get("unresolved"):
        # A failed edit must not make "these people" or "this file" point to
        # an older, broader result. Its explicit refresh remains available.
        previous = {}
    if refresh or file_only:
        if file_only and ctx.get("pending"):
            pending = ctx["pending"]
            pending["as_file"] = True
            return {
                "kind": "clarify", "message": "Сначала уточните условия отчета.",
                "choices": [item[0] for item in pending["options"]], "slot": pending["slot"],
                "context": signing.dumps(ctx, salt=SALT, compress=True),
            }
        if not ctx["ready"] or not previous:
            if file_only:
                return {
                    "kind": "clarify", "message": "Что выгрузить в Excel?", "context": None,
                    "choices": ["Выгрузи участников", "Выгрузи регистрации"] + (
                        ["Выгрузи сданные решения"] if program.is_competitive else []
                    ),
                }
            raise ReportError("Сначала сформируйте отчет.")
        parsed = {"kind": "report", "plan": previous, "pending": None, "message": "", "choices": []}
    else:
        options = {
            "today": now.date(), "years": _years(program, now), "competitive": program.is_competitive,
            "as_file": as_file,
        }
        infer = partial(provider.infer_v2, attempt) if provider.ai_enabled() else None
        try:
            parsed = report_parser_v2.parse_message(
                message, previous, ctx.get("pending"), infer=infer, **options,
            )
        except InvalidProposal:
            parsed = report_dialog.unsupported("invalid_plan")
        except ReportError as error:
            if error.status != 503 or error.detail != provider.UNAVAILABLE:
                raise
            # Use only the fully grounded local interpretation when transport fails.
            parsed = report_parser_v2.parse_message(message, previous, ctx.get("pending"), **options)
            if parsed["kind"] == "unsupported":
                raise
    plan, pending = parsed.pop("plan"), parsed.pop("pending")
    as_file = parsed.pop("as_file", as_file)
    attempt.metric = _metric(plan or (pending or {}).get("plan") or previous)
    if parsed["kind"] == "report":
        program = require_program(user, program.pk)
        if plan["metric"] == "submissions" and not program.is_competitive:
            parsed.update(kind="unsupported", message="В этой программе сдача решений не предусмотрена.",
                          reason="no_submissions")
        else:
            try:
                if file_only and ctx.get("result_id"):
                    # "Теперь в Excel" refers to exactly the figures already shown.
                    # Keep both the original timestamp and the original expiry.
                    snapshot = _get_snapshot(user, program, ctx["result_id"])
                    parsed["report"] = dict(snapshot.response["report"], presentation="file", id=str(attempt.pk))
                else:
                    parsed["report"] = calculate_v2(program, plan, timezone.now(), attempt.pk, as_file=as_file)
                parsed["message"] = "Отчет готов."
                ctx.update(state=plan, ready=True, pending=None, as_file=as_file, result_id=str(attempt.pk))
            except Clarification as clarification:
                if clarification.slot:
                    parsed = report_dialog.value_clarification(plan, clarification)
                    pending = parsed.pop("pending")
                    parsed.pop("plan")
                else:
                    parsed.update(kind="clarify", message=str(clarification), choices=clarification.choices)
    ctx["unresolved"] = parsed["kind"] != "report"
    if parsed["kind"] == "clarify":
        if pending and as_file:
            pending["as_file"] = True
        ctx["pending"] = pending
    require_program(user, program.pk)
    parsed["context"] = signing.dumps(ctx, salt=SALT, compress=True) if ctx["state"] or ctx.get("pending") else None
    return parsed


def _answer(user, program, payload, ctx, now, attempt, message):
    state = ctx["state"]
    enabled = getattr(settings, "REPORT_ASSISTANT_V2_ENABLED", True)
    if enabled and not (state.get("pending_period") or state.get("pending_groups")):
        return _answer_v2(user, program, payload, ctx, now, attempt, message)
    if state.get("v") == 2 or ctx.get("pending"):
        raise ReportError("Настройки помощника обновились. Начните новый запрос.")
    return _answer_v1(user, program, payload, ctx, now, attempt, message)


def ask(user, pk, payload, source):
    started = monotonic()
    program = require_program(user, pk)
    if isinstance(payload, dict) and set(payload) == {"shown"}:
        try:
            result_id = UUID(str(payload["shown"]))
        except ValueError:
            raise ReportError("Некорректный идентификатор отчета.") from None
        result = _get_snapshot(user, program, result_id)
        if result.attempt.kind != "report":
            raise ReportError("Сначала сформируйте отчет.")
        event_id = uuid5(result_id, "shown")
        ReportAttempt.objects.get_or_create(
            id=event_id,
            defaults={
                "scenario": result.attempt.scenario,
                "kind": "shown",
                "source": source,
                "metric": result.attempt.metric,
                "scenario_ms": _scenario_ms(result),
            },
        )
        return {"ok": True}
    message = _validate(payload)
    now = timezone.now().astimezone(MSK)
    ctx = _context(payload.get("context"), user, program, now)
    key = _attempt_id(user, program, payload.get("request_id"))
    attempt, new = ReportAttempt.objects.get_or_create(
        pk=key,
        defaults={
            "scenario": ctx["scenario"],
            "source": source,
            "metric": _metric(ctx["state"]),
            "retry": payload.get("retry", False),
            "refresh": payload.get("refresh", False),
        },
    )
    if not new:
        if attempt.kind == "started":
            raise ReportError("Этот запрос уже обрабатывается.", 409)
        if attempt.kind in ("error", "limit"):
            raise ReportError("Повторите запрос.", 503)
        return _get_snapshot(user, program, key).response
    try:
        response = _answer(user, program, payload, ctx, now, attempt, message)
    except ReportError as error:
        attempt.kind = "limit" if error.status == 429 else "error"
        raise
    except Exception:
        attempt.kind = "error"
        raise
    finally:
        attempt.elapsed_ms = int((monotonic() - started) * 1000)
        attempt.scenario_ms = max(0, int(timezone.now().timestamp() * 1000) - ctx["start_ms"])
        if attempt.kind != "started":
            attempt.save()
    with transaction.atomic():
        attempt.kind = response["kind"]
        attempt.save()
        expires_at = timezone.now() + RESULT_TTL
        if "report" in response:
            report = response["report"]
            if report.get("expires_at"):
                expires_at = datetime.fromisoformat(report["expires_at"])
            report["expires_at"] = expires_at.isoformat()
        ReportResult.objects.create(
            attempt=attempt,
            manager=user,
            program=program,
            expires_at=expires_at,
            response=response,
        )
    ReportResult.objects.filter(expires_at__lt=now - timedelta(hours=1)).delete()
    return response


def _scenario_ms(result):
    elapsed = int((timezone.now() - result.attempt.created_at).total_seconds() * 1000)
    return result.attempt.scenario_ms + max(0, elapsed - result.attempt.elapsed_ms)


def download(user, pk, result_id, source):
    started = monotonic()
    program = require_program(user, pk)
    result = _get_snapshot(user, program, result_id)
    if "report" not in result.response:
        raise ReportError("Сначала сформируйте отчет.")
    response = excel_response(result.response["report"])
    require_program(user, pk)
    ReportAttempt.objects.create(
        scenario=result.attempt.scenario,
        kind="download",
        source=source,
        metric=result.attempt.metric,
        elapsed_ms=int((monotonic() - started) * 1000),
        scenario_ms=_scenario_ms(result),
    )
    return response
