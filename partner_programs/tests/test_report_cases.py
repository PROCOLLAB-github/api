from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from partner_programs.models import (
    PartnerProgramField,
    PartnerProgramFieldValue,
    PartnerProgramProject,
)
from partner_programs.services import (
    management_project_actions,
    solution_submission_actions,
)
from partner_programs.services.project_fields import submit_program_project
from partner_programs.services.report_cases import (
    NO_CASE_AT_SUBMISSION,
    UNKNOWN_ORIGINAL_CASE,
    submission_counts,
)
from partner_programs.solution_models import (
    ProgramSolution,
    ProgramSolutionAnswer,
    ProgramSolutionMember,
    SolutionAdministrativeChange,
)
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_program_project,
    create_project,
    create_user,
)
from partner_programs.tests.test_solution_case_actions import CaseFixture
from projects.models import Project


class ProjectReportCasesTests(TestCase):
    def setUp(self):
        self.program = create_partner_program(
            is_competitive=True, program_format="hackathon"
        )
        self.manager = create_user()
        self.program.managers.add(self.manager)
        self.case = PartnerProgramField.objects.create(
            partner_program=self.program,
            name="case",
            label="Кейс",
            field_type="select",
            is_required=True,
            show_filter=True,
            options="Банк|Город",
        )

    def new_link(self):
        leader = create_program_member(self.program).user
        link = create_program_project(self.program, project=create_project(leader=leader))
        PartnerProgramFieldValue.objects.create(
            program_project=link, field=self.case, value_text="Банк"
        )
        return link

    def management_action(self, data):
        preview = management_project_actions.preview_action(
            self.program.pk, self.manager, data
        )
        self.assertTrue(preview["can_apply"], preview["items"])
        return management_project_actions.apply_action(
            self.program.pk,
            self.manager,
            {**data, "preview_token": preview["preview_token"]},
        )

    def test_participant_and_bulk_manager_save_first_case(self):
        first, second, third = self.new_link(), self.new_link(), self.new_link()
        submit_program_project(first.pk, first.project.leader)
        self.management_action(
            {"action": "submit", "ids": [first.pk, second.pk, third.pk]}
        )
        with self.assertRaises(ValidationError):
            submit_program_project(first.pk, first.project.leader)
        self.management_action(
            {"action": "change_case", "ids": [first.pk], "case_name": "Город"}
        )
        PartnerProgramField.objects.filter(pk=self.case.pk).update(options="Город")
        Project.objects.filter(pk=first.project_id).update(draft=True)
        for link in (first, second, third):
            link.refresh_from_db()
            self.assertEqual(link.original_case_name, "Банк")
        self.assertEqual(first.field_values.get(field=self.case).value_text, "Город")
        self.assertEqual(first.submitted_form["fields"][0]["value"], "Банк")
        first.original_case_name = "Измененное название"
        first.save()
        first.refresh_from_db()
        self.assertEqual(first.original_case_name, "Банк")
        self.assertEqual(submission_counts(self.program)[0]["Банк"], 3)

    def test_successful_submission_without_case_is_frozen(self):
        program = create_partner_program(
            is_competitive=True, program_format="accelerator"
        )
        leader = create_program_member(program).user
        link = create_program_project(program, project=create_project(leader=leader))
        submit_program_project(link.pk, leader)
        link.refresh_from_db()
        self.assertEqual(link.original_case_name, "")
        self.assertEqual(submission_counts(program)[0][NO_CASE_AT_SUBMISSION], 1)

    def test_legacy_projects_scoping_dates_and_query_count(self):
        start = timezone.now().replace(microsecond=0)
        end = start + timedelta(days=1)

        def historical(stamp, snapshot):
            link = self.new_link()
            PartnerProgramProject.objects.filter(pk=link.pk).update(
                submitted=True, datetime_submitted=stamp, submitted_form=snapshot
            )
            return link

        known = {"fields": [{"name": "case", "value": "Кейс из архива"}]}
        missing = historical(None, None)
        historical(start, known)
        historical(end - timedelta(seconds=1), {"fields": []})
        historical(end, known)
        historical(start - timedelta(seconds=1), {"fields": [{"name": "case"}]})
        create_program_project(create_partner_program(), submitted=True)
        self.new_link()
        missing.refresh_from_db()
        missing.save()
        self.assertIsNone(missing.submitted_form)

        with self.assertNumQueries(2):
            counts, without_date = submission_counts(self.program, start, end)
        self.assertEqual(without_date, 1)
        self.assertEqual(counts["Кейс из архива"], 1)
        self.assertEqual(counts[NO_CASE_AT_SUBMISSION], 1)
        self.assertEqual(counts[UNKNOWN_ORIGINAL_CASE], 0)
        self.assertEqual(counts["Банк"], 0)
        counts, without_date = submission_counts(self.program)
        self.assertEqual(without_date, 0)
        self.assertEqual(counts["Кейс из архива"], 2)
        self.assertEqual(counts[UNKNOWN_ORIGINAL_CASE], 2)

    def test_reserved_names_keep_their_own_counts_and_do_not_shadow_case_titles(self):
        display_name = f"Кейс «{NO_CASE_AT_SUBMISSION}»"
        configured_name = f"{display_name} (2)"
        PartnerProgramField.objects.filter(pk=self.case.pk).update(
            options=configured_name
        )
        names = (None, "", NO_CASE_AT_SUBMISSION, UNKNOWN_ORIGINAL_CASE, display_name)
        for name in names:
            link = create_program_project(self.program, submitted=True)
            PartnerProgramProject.objects.filter(pk=link.pk).update(
                submitted_form=(
                    {"fields": [{"name": "case", "value": name}]}
                    if name is not None
                    else None
                )
            )

        counts, _ = submission_counts(self.program)
        self.assertEqual(sum(counts.values()), len(names))
        self.assertEqual(counts[NO_CASE_AT_SUBMISSION], 1)
        self.assertEqual(counts[UNKNOWN_ORIGINAL_CASE], 1)
        self.assertEqual(counts[f"{display_name} (3)"], 1)
        self.assertEqual(counts[f"Кейс «{UNKNOWN_ORIGINAL_CASE}»"], 1)
        self.assertEqual(counts[display_name], 1)
        self.assertEqual(counts[configured_name], 0)


class SolutionReportCasesTests(CaseFixture, TestCase):
    def test_submitted_case_survives_moves_and_legacy_backfill(self):
        submitted = self.submit()
        self.assertEqual(submitted.status_code, 200, submitted.data)
        self.solution.refresh_from_db()
        self.assertEqual(self.solution.original_case_name, "Задача 1")
        self.assertEqual(self.apply(self.command_case()).status_code, 200)
        self.assertEqual(self.apply(self.command_case("Задача 1")).status_code, 200)
        self.assertEqual(self.apply(self.command_case()).status_code, 200)
        self.solution.refresh_from_db()
        self.assertEqual(self.solution.original_case_name, "Задача 1")
        self.assertEqual(submission_counts(self.program)[0]["Задача 1"], 1)

        ProgramSolution.objects.filter(pk=self.solution.pk).update(
            original_case_name=None
        )
        configured_id = self.fields["select"]["id"]
        PartnerProgramField.objects.filter(pk=configured_id).update(
            options=self.target, solution_options=[self.target]
        )
        with self.assertNumQueries(2):
            counts, _ = submission_counts(self.program)
        self.assertEqual(counts["Задача 1"], 1)
        self.assertEqual(counts[self.target], 0)

        def backfill(*args):
            output = StringIO()
            call_command(
                "backfill_report_original_cases",
                *args,
                program_id=self.program.pk,
                stdout=output,
            )
            self.solution.refresh_from_db()
            return output.getvalue()

        snapshot = self.solution.submission_snapshot
        answers = list(self.solution.answers.order_by("pk").values())
        self.assertIn("К фиксации 1", backfill("--dry-run"))
        self.assertIsNone(self.solution.original_case_name)
        self.assertIn("Зафиксировано 1", backfill())
        self.assertEqual(self.solution.original_case_name, "Задача 1")
        self.assertIn("Зафиксировано 0", backfill())
        self.assertEqual(self.solution.submission_snapshot, snapshot)
        self.assertEqual(list(self.solution.answers.order_by("pk").values()), answers)

    def test_earliest_audit_uses_its_own_case_field_and_never_uses_current_case(self):
        self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(self.apply(self.command_case()).status_code, 200)
        change = SolutionAdministrativeChange.objects.get(solution=self.solution)
        former_field_id = 100000
        before = {
            "form": {"fields": [{"id": former_field_id, "purpose": "case"}]},
            "answers": [{"field_id": former_field_id, "value": "Исходное название"}],
        }
        SolutionAdministrativeChange.objects.filter(pk=change.pk).update(
            before_snapshot=before
        )
        ProgramSolution.objects.filter(pk=self.solution.pk).update(
            original_case_name=None
        )
        self.assertEqual(submission_counts(self.program)[0]["Исходное название"], 1)
        before["answers"] = []
        SolutionAdministrativeChange.objects.filter(pk=change.pk).update(
            before_snapshot=before
        )
        counts, _ = submission_counts(self.program)
        self.assertEqual(counts[UNKNOWN_ORIGINAL_CASE], 1)
        self.assertEqual(counts[self.target], 0)

    def test_manager_bulk_and_archive(self):
        captain = create_program_member(self.program).user
        second = ProgramSolution.objects.create(program=self.program, captain=captain)
        ProgramSolutionMember.objects.create(solution=second, user=captain)
        ProgramSolutionAnswer.objects.bulk_create(
            [
                ProgramSolutionAnswer(
                    solution=second, field_id=answer.field_id, value=answer.value
                )
                for answer in self.solution.answers.all()
            ]
        )
        data = {"action": "submit", "ids": [self.solution.pk, second.pk]}
        preview = solution_submission_actions.preview(self.program.pk, self.manager, data)
        self.assertTrue(preview["can_apply"], preview)
        solution_submission_actions.apply(
            self.program.pk,
            self.manager,
            {**data, "preview_token": preview["preview_token"]},
        )
        self.solution.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(self.solution.original_case_name, "Задача 1")
        self.assertEqual(second.original_case_name, "Задача 1")
        ProgramSolution.objects.filter(pk=second.pk).update(original_case_name=None)
        stamp = self.solution.submitted_at
        counts, _ = submission_counts(self.program, stamp, stamp + timedelta(seconds=1))
        self.assertEqual(counts["Задача 1"], 2)
        counts, _ = submission_counts(self.program, end=stamp)
        self.assertEqual(counts["Задача 1"], 0)
        ProgramSolution.objects.filter(pk=self.solution.pk).update(
            archived_at=timezone.now(), archive_reason="detached", archive_snapshot={}
        )
        self.assertEqual(submission_counts(self.program)[0]["Задача 1"], 1)
