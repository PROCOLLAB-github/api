from django.core.management.base import BaseCommand

from partner_programs.models import PartnerProgramProject
from partner_programs.services.report_cases import (
    legacy_case_snapshots,
    project_snapshot_case,
    solution_snapshot_case,
)
from partner_programs.solution_models import ProgramSolution


class Command(BaseCommand):
    help = "Фиксирует исходные кейсы по сохраненным снимкам сдачи и истории смены кейса."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Только показать итог."
        )
        parser.add_argument(
            "--program-id", type=int, help="Ограничить обработку программой."
        )

    def handle(self, *args, **options):
        project_links = PartnerProgramProject.objects.filter(submitted=True)
        solutions = ProgramSolution.objects.filter(status="submitted")
        program_id = options["program_id"]
        if program_id is not None:
            project_links = project_links.filter(partner_program_id=program_id)
            solutions = solutions.filter(program_id=program_id)
        dry_run = options["dry_run"]
        for label, rows, parse in (
            ("Проекты", project_links, project_snapshot_case),
            ("Решения", solutions, solution_snapshot_case),
        ):
            pending = rows.filter(original_case_name__isnull=True)
            last_pk = 0
            known = unknown = 0
            while batch := list(
                legacy_case_snapshots(pending.filter(pk__gt=last_pk).order_by("pk"))[:500]
            ):
                last_pk = batch[-1][0]
                updates = []
                for pk, snapshot in batch:
                    name = parse(snapshot)
                    if name is not None:
                        updates.append(rows.model(pk=pk, original_case_name=name))
                unknown += len(batch) - len(updates)
                known += (
                    len(updates)
                    if dry_run
                    else pending.bulk_update(updates, ["original_case_name"])
                )
            result = "К фиксации" if dry_run else "Зафиксировано"
            self.stdout.write(
                f"{label}. {result} {known}. Исходный кейс неизвестен у {unknown}."
            )
