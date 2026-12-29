import json
from datetime import datetime
from unittest.mock import patch

import requests
from django.test import TestCase, override_settings

from report_assistant import provider
from report_assistant.calculations import MSK
from report_assistant.errors import ReportError
from report_assistant.models import MonthlySpend, ReportAttempt
from report_assistant.tests.test_provider import completion
from scripts import benchmark_report_assistant_dev as qa


@override_settings(REPORT_AI_MONTHLY_RUB="27", REPORT_AI_INPUT_MICRORUB=100, REPORT_AI_OUTPUT_MICRORUB=200)
class ReconciliationTests(TestCase):
    def setUp(self):
        self.ledger = MonthlySpend.objects.create(month="2026-12-01", spent_microrub=25_634_700)
        records = [
            (201, 646, 78, 80200), (202, 642, 72, 78600), (203, 645, 102, 84900),
            (204, 647, 58, 76300), (205, 649, 83, 81500), (1202, 657, 70, 79700),
            (1204, 662, 56, 77400), (1201, 0, 0, 1482200), (1203, 0, 0, 1479900),
            (1205, 0, 0, 1471000), (301, 0, 0, 0),
        ]
        with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 28, 17, tzinfo=MSK)):
            for index, incoming, outgoing, cost in records:
                ReportAttempt.objects.create(
                    id=qa.key(index), scenario=qa.key(0), source="qa", kind="qa",
                    input_tokens=incoming, output_tokens=outgoing, cost_microrub=cost,
                    cost_uncertain=index in (1201, 1203, 1205),
                )

    def reconcile(self):
        with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 29, tzinfo=MSK)):
            with patch.object(qa, "emit"):
                qa.reconcile_dec28()

    def test_exact_credit_only_once(self):
        self.reconcile()
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.ledger.refresh_from_db()
        self.assertEqual(self.ledger.spent_microrub, 21_201_600)
        self.assertEqual(ReportAttempt.objects.filter(kind="qa_reconciled", cost_microrub=0).count(), 3)
        self.assertEqual(ReportAttempt.objects.get(pk=qa.key(1202)).cost_microrub, 79700)
        self.assertEqual(ReportAttempt.objects.get(pk=qa.key(301)).kind, "qa")
        self.assertEqual(ReportAttempt.objects.count(), 11)

    def test_last_attempt_mismatch_rolls_back_first_two(self):
        ReportAttempt.objects.filter(pk=qa.key(1205)).update(cost_microrub=1471001)
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.ledger.refresh_from_db()
        self.assertEqual(self.ledger.spent_microrub, 25_634_700)
        self.assertEqual(ReportAttempt.objects.filter(cost_uncertain=True).count(), 3)

    def test_unknown_usage_or_live_hold_stops_reconciliation(self):
        MonthlySpend.objects.update(reserved_microrub=1)
        with self.assertRaises(RuntimeError):
            self.reconcile()
        MonthlySpend.objects.update(reserved_microrub=0)
        ReportAttempt.objects.filter(pk=qa.key(201)).update(input_tokens=645)
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.assertEqual(ReportAttempt.objects.filter(cost_uncertain=True).count(), 3)

    def test_v2_read_timeout_no_retry(self):
        self.reconcile()
        with patch.object(provider.requests, "post", side_effect=requests.ReadTimeout()) as send:
            with self.assertRaises(ReportError) as failed:
                provider.infer_v2(ReportAttempt(), "Сколько участников?", {})
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.kwargs["timeout"], (3, 18))
            self.assertIsInstance(failed.exception.__context__, requests.ReadTimeout)
            self.assertEqual(failed.exception.status, 503)
        with patch.object(provider.requests, "post", return_value=completion(json.dumps({}), 646, 78)) as send:
            self.assertEqual(provider.infer_v2(ReportAttempt(), "Сколько участников?", {}), {})
            self.assertEqual(send.call_count, 1)
