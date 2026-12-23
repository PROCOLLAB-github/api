"""The site and admin share all authorization, parsing, calculation and downloads."""

from datetime import timedelta
from functools import partial
from time import monotonic
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone

from partner_programs.models import PartnerProgram
from partner_programs.permissions import active_programs
from partner_programs.services.report_parser import parse_message

from . import provider
from .calculations import MSK, calculate
from .errors import Clarification, ReportError
from .excel import excel_response
from .models import ReportAttempt, ReportResult

RESULT_TTL = timedelta(minutes=30)
CONTEXT_TTL = 12 * 3600
SALT = "report-assistant.context.v1"
EXPIRED = "Срок действия отчета истек. Обновите отчет, чтобы скачать новый файл."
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
        raise ReportError("Введите запрос или выберите обновление отчета.")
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


def _answer(user, program, payload, ctx, now, attempt, message):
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
            "metric": ctx["state"].get("report") or "",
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
        ReportResult.objects.create(
            attempt=attempt,
            manager=user,
            program=program,
            expires_at=timezone.now() + RESULT_TTL,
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
