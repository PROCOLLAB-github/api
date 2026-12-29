"""Alice can return a constrained query patch only. No database or tool access."""

import json
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings
from django.db.models import F
from django.utils import timezone

from partner_programs.services import report_intent, report_parser

from .calculations import MSK
from .errors import InvalidProposal, ReportError
from .models import MonthlySpend

logger = logging.getLogger(__name__)
ENDPOINT = "https://ai.api.cloud.yandex.net/foundationModels/v1/completion"
MAX_OUTPUT = 384
MAX_INPUT = 65536
UNAVAILABLE = "Не удалось разобрать запрос. Условия сохранены. Попробуйте повторить."
EXHAUSTED = "Лимит ИИ-запросов исчерпан. Готовые отчеты и обычные выгрузки доступны."


def ai_enabled():
    if not settings.REPORT_AI_API_KEY or not settings.REPORT_AI_FOLDER_ID:
        return False
    raw = settings.REPORT_AI_EXPIRES_AT
    if not raw:
        return True
    try:
        expiry = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return False
    return timezone.is_aware(expiry) and timezone.now() < expiry


def _limit():
    raw = settings.REPORT_AI_MONTHLY_RUB
    if raw in (None, ""):
        return None
    try:
        amount = Decimal(str(raw))
        if amount.is_finite() and 0 <= amount <= 10**9:
            return int(amount * 10**6)
    except InvalidOperation:
        pass
    raise ReportError("Проверьте настройку лимита ИИ-запросов.", 503)


def _price(incoming, outgoing):
    rate_in, rate_out = settings.REPORT_AI_INPUT_MICRORUB, settings.REPORT_AI_OUTPUT_MICRORUB
    if min(rate_in, rate_out) <= 0:
        raise ReportError("Проверьте настройку тарифа ИИ-запросов.", 503)
    return incoming * rate_in + outgoing * rate_out


def _reservation(body):
    # This request contains text only. Allow one token per ASCII-escaped JSON
    # byte (six bytes per Cyrillic letter), plus room for model chat framing.
    # Actual billed tokens are always taken from usage, even above this estimate.
    request_bytes = len(json.dumps(body, ensure_ascii=True))
    return _price(min(MAX_INPUT, request_bytes + 2048), MAX_OUTPUT)


def reserve(month, maximum, limit):
    MonthlySpend.objects.get_or_create(month=month)
    ledger = MonthlySpend.objects.filter(month=month)
    if limit is not None:
        ledger = ledger.filter(spent_microrub__lte=limit - maximum - F("reserved_microrub"))
    if not ledger.update(reserved_microrub=F("reserved_microrub") + maximum):
        raise ReportError(EXHAUSTED, 429)


def settle(month, maximum, actual, limit):
    ledger = MonthlySpend.objects.filter(month=month)
    ledger.update(
        spent_microrub=F("spent_microrub") + actual,
        reserved_microrub=F("reserved_microrub") - maximum,
    )
    if limit and ledger.filter(warned=False, spent_microrub__gte=(limit * 8 // 10)).update(warned=True):
        logger.warning("Израсходовано не менее 80%% месячного лимита ИИ-запросов за %s", month)


def infer(attempt, message, previous):
    context = {k: previous[k] for k in ("report", "start", "end", "team", "group_by") if previous.get(k)}
    try:
        return report_parser.model_patch(json.loads(_complete(attempt, message, context, report_parser)), message)
    except (TypeError, ValueError, RecursionError):
        raise ReportError(UNAVAILABLE, 503) from None


def infer_v2(attempt, message, previous):
    # Do not send prior user-supplied names, program details or aggregate values.
    context = {
        key: previous[key] for key in ("metric", "start", "end", "group_by", "measures")
        if previous.get(key)
    }
    for scope in ("filters", "subset"):
        if previous.get(scope):
            context[scope] = [[field, op] for field, op, _ in previous[scope]]
    text = _complete(attempt, message, context, report_intent)
    try:
        return json.loads(text, object_pairs_hook=_unique)
    except (TypeError, ValueError, RecursionError):
        raise InvalidProposal from None


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _complete(attempt, message, context, parser):
    body = {
        "modelUri": f"gpt://{settings.REPORT_AI_FOLDER_ID}/aliceai-llm-flash",
        "completionOptions": {"stream": False, "temperature": 0, "maxTokens": str(MAX_OUTPUT)},
        "messages": [
            {"role": "system", "text": parser.PROMPT},
            {
                "role": "user",
                "text": json.dumps({"message": message, "previous": context}, ensure_ascii=False),
            },
        ],
        "jsonSchema": {"schema": parser.JSON_SCHEMA},
    }
    month = timezone.now().astimezone(MSK).date().replace(day=1)
    limit = _limit()
    maximum = _reservation(body)
    reserve(month, maximum, limit)
    # A timeout may happen after billing. Keep the reservation as uncertain spend
    # until reconciled with the provider rather than reopening the same budget.
    attempt.cost_uncertain = True
    attempt.cost_microrub = maximum
    try:
        response = requests.post(
            ENDPOINT,
            json=body,
            timeout=(3, 18 if parser is report_intent else 12),
            allow_redirects=False,
            headers={
                "Authorization": "Api-Key " + settings.REPORT_AI_API_KEY,
                "x-folder-id": settings.REPORT_AI_FOLDER_ID,
                "x-data-logging-enabled": "false",
            },
        )
        if response.status_code in (400, 401, 403, 404, 429):
            # The service rejected the request before generation. Never log
            # payloads, headers or the provider's error body.
            logger.warning("Сервис ИИ отклонил запрос отчета, HTTP %s", response.status_code)
            attempt.cost_uncertain = False
            attempt.cost_microrub = 0
            raise ReportError(UNAVAILABLE, 503)
        response.raise_for_status()
        result = response.json()["result"]
        usage = result["usage"]
        incoming = int(usage["inputTextTokens"])
        outgoing = int(usage["completionTokens"])
        if not (0 <= incoming <= MAX_INPUT and 0 <= outgoing <= MAX_OUTPUT):
            raise ValueError
        attempt.input_tokens, attempt.output_tokens = incoming, outgoing
        attempt.cost_microrub = _price(incoming, outgoing)
        attempt.cost_uncertain = False
        alternative = result["alternatives"][0]
        if alternative.get("status") != "ALTERNATIVE_STATUS_FINAL":
            raise ValueError
        return alternative["message"]["text"]
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise ReportError(UNAVAILABLE, 503) from None
    finally:
        settle(month, maximum, attempt.cost_microrub, limit)
