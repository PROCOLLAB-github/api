"""Dev acceptance in the deployed container. Roll back technical events and test records."""

import os
import sys
from collections import Counter
from datetime import datetime, time, timedelta
from io import BytesIO
from time import monotonic
from uuid import uuid4


def check(condition, description):
    if not condition:
        raise RuntimeError(description)


def verify():
    from django.conf import settings
    from django.core.management import call_command
    from django.db import transaction
    from django.test import override_settings
    from django.utils import timezone
    from openpyxl import load_workbook
    from rest_framework.test import APIClient

    from partner_programs.models import PartnerProgram, PartnerProgramProject, PartnerProgramUserProfile
    from partner_programs.permissions import active_programs
    from partner_programs.solution_models import ProgramSolution, ProgramSolutionMember
    from partner_programs.tests.helpers import create_user
    from projects.models import Collaborator
    from report_assistant.calculations import MSK, NO_CITY
    from report_assistant.provider import ai_enabled
    from report_assistant.tests.fixtures import control_program

    check(settings.REPORT_ASSISTANT_ENABLED, "The assistant is disabled")
    options = {"secure": True, "HTTP_HOST": "dev.procollab.ru"}
    client = APIClient()

    def ask(program, text, context=None):
        started = monotonic()
        result = client.post(
            f"/programs/{program.pk}/report-assistant/",
            {"message": text, "context": context},
            format="json",
            **options,
        )
        check(result.status_code == 200 and result.data["kind"] == "report", "Expected a report")
        report = result.data["report"]
        response = client.get(f"/programs/{program.pk}/report-assistant/{report['id']}/excel/", **options)
        check(response.status_code == 200, "Download failed")
        sheet = load_workbook(BytesIO(response.content), read_only=True).active
        rows = list(sheet.values)
        end = 6 + len(report["rows"])
        check(
            rows[1][1] == report["program"]
            and rows[2][1] == report["period"]
            and rows[3][1] == report["generated_at"],
            "Workbook header differs",
        )
        check(
            [list(r) for r in rows[6:end]] == report["rows"] and rows[end][1] == report["total"],
            "Workbook values differ",
        )
        sys.stdout.write(f"Report + Excel verified in {int((monotonic() - started) * 1000)} ms\n")
        return report, result.data["context"]

    def existing():
        eligible = (
            active_programs(
                PartnerProgram.objects.filter(
                    is_competitive=True,
                    datetime_finished__lt=timezone.now(),
                    managers__is_active=True,
                    partner_program_profiles__user__isnull=False,
                )
            )
            .distinct()
            .order_by("-datetime_finished")
        )
        for program in eligible[:100]:
            separate = program.solution_storage_mode == "solution"
            if separate:
                works = ProgramSolution.objects.filter(program=program, status="submitted")
                timestamp = "submitted_at"
                leaders = ProgramSolution.objects.filter(program=program).values_list("captain_id", flat=True)
                members = ProgramSolutionMember.objects.filter(
                    solution__program=program, solution__archived_at__isnull=True
                ).values_list("user_id", flat=True)
            else:
                links = PartnerProgramProject.objects.filter(partner_program=program)
                works = links.filter(submitted=True)
                timestamp = "datetime_submitted"
                leaders = links.values_list("project__leader_id", flat=True)
                members = Collaborator.objects.filter(
                    project__program_links__partner_program=program
                ).values_list("user_id", flat=True)
            latest = (
                works.exclude(**{timestamp: None})
                .order_by("-" + timestamp)
                .values_list(timestamp, flat=True)
                .first()
            )
            if not latest:
                continue
            start = datetime.combine(latest.astimezone(MSK).date(), time.min, tzinfo=MSK)
            expected = works.filter(
                **{timestamp + "__gte": start, timestamp + "__lt": start + timedelta(days=1)}
            ).count()
            profiles = PartnerProgramUserProfile.objects.filter(partner_program=program, user__isnull=False)
            last = profiles.latest("datetime_created").datetime_created.astimezone(MSK)
            first = last.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            stop = (first + timedelta(days=32)).replace(day=1)
            team = set(leaders) | set(members)
            people = dict(
                profiles.filter(datetime_created__gte=first, datetime_created__lt=stop).values_list(
                    "user_id", "user__city"
                )
            )
            expected_cities = Counter(
                (city or "").strip() or NO_CITY for uid, city in people.items() if uid not in team
            )
            client.force_authenticate(program.managers.filter(is_active=True).first())
            report, _ = ask(program, f"Сколько решений по каждому кейсу за {start:%d.%m.%Y}?")
            check(
                sum(r[1] for r in report["rows"]) == report["total"] == expected, "Submission total differs"
            )
            text = (
                f"Сколько участников без команды с {first:%d.%m.%Y} по {stop - timedelta(days=1):%d.%m.%Y}?"
            )
            report, context = ask(program, text)
            check(report["total"] == sum(expected_cities.values()), "Participant count differs")
            cities, _ = ask(program, "Разбей по городам", context)
            check(dict(cities["rows"]) == expected_cities, "Participant cities differ")
            sys.stdout.write(
                "Completed Dev program: independent day total, membership and city groups match\n"
            )
            return
        sys.stdout.write(
            "No eligible completed program with dated submissions among last 100; synthetic checks only\n"
        )

    sys.stdout.write(f"Provider configured: {ai_enabled()}. Control run uses the local parser only.\n")
    with transaction.atomic(), override_settings(REPORT_AI_API_KEY=""):
        existing()
        key = uuid4().hex[:12]
        actor = create_user(email=f"reports-{key}@example.invalid", password=None, is_active=True)
        client.force_authenticate(actor)
        for mode in ["legacy_project"] + (["solution"] if settings.PROGRAM_SOLUTIONS_ENABLED else []):
            program, _ = control_program(mode, prefix=key + mode)
            program.managers.add(actor)
            cases, context = ask(program, "Сколько решений по каждому кейсу за 20 декабря?")
            check(
                cases["total"] == 100 and sorted(r[1] for r in cases["rows"]) == [2, 8, 38, 52],
                "Control totals",
            )
            filtered, _ = ask(program, "Только Логистика", context)
            check(filtered["total"] == 52 and "8 работ" in filtered["notes"][0], "Unknown cases")
            users, context = ask(program, "Сколько из зарегистрировавшихся в декабре сейчас без команды?")
            grouped, _ = ask(program, "Разбей по городам", context)
            check(
                users["total"] == grouped["total"] == 34
                and sorted(r[1] for r in grouped["rows"]) == [7, 12, 15],
                "Control group totals",
            )
            program.managers.remove(actor)
            url = f"/programs/{program.pk}/report-assistant/{cases['id']}/excel/"
            check(client.get(url, **options).status_code == 403, "Revoked access")
            sys.stdout.write(f"{mode}: both control dialogs, files and revocation verified\n")
        transaction.set_rollback(True)
    sys.stdout.write("Control changes rolled back\n")
    # Only aggregate counters from real attempts, after rolling back all fixtures.
    call_command("report_assistant_stats", no_color=True)


if __name__ == "__main__":
    if os.environ.get("VERIFY_PHASE") != "verify_report_assistant":
        raise SystemExit("DEV verification phase required")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "procollab.settings")
    import django

    django.setup()
    verify()
