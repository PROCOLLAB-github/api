"""Fixed, fictitious control program. No customer data or network requests."""

from datetime import datetime, timedelta

from django.contrib.auth import get_user_model

from partner_programs.models import PartnerProgramProject, PartnerProgramUserProfile
from partner_programs.solution_models import ProgramSolution
from partner_programs.tests.helpers import create_partner_program
from projects.models import Project

from report_assistant.calculations import MSK

DEC20 = datetime(2025, 12, 20, tzinfo=MSK)


def control_program(mode="legacy_project", prefix="control", size=100):
    program = create_partner_program(
        name="Зимний хакатон",
        tag=f"qa-{prefix}",
        program_format="hackathon",
        solution_storage_mode=mode,
        is_competitive=True,
        datetime_started=DEC20.replace(month=11),
        datetime_registration_ends=DEC20 + timedelta(days=1),
        datetime_finished=DEC20 + timedelta(days=4),
    )
    user_model = get_user_model()
    cities = ["Москва"] * 15 + ["Казань"] * 12 + ["", None, "  ", "", "", "", None]
    users = user_model.objects.bulk_create(
        [
            user_model(
                email=f"{prefix}-{i}@example.test",
                is_active=True,
                first_name="Тест",
                last_name="Участник",
                birthday="2000-01-01",
                city=cities[i] if i < 34 else "Москва",
            )
            for i in range(size)
        ]
    )
    profiles = PartnerProgramUserProfile.objects.bulk_create(
        [
            PartnerProgramUserProfile(user=user, partner_program=program, partner_program_data={})
            for user in users
        ]
    )
    PartnerProgramUserProfile.objects.filter(partner_program=program).update(datetime_created=DEC20)
    PartnerProgramUserProfile.objects.filter(pk__in=[p.pk for p in profiles[95:100]]).delete()
    # 61 of 95 accounts have a team. For the other works use captains with no current registration.
    extra = user_model.objects.bulk_create(
        [user_model(email=f"{prefix}-guest-{i}@example.test", birthday="1999-01-01") for i in range(34)]
    )
    leaders = users[34:] + extra
    cases = ["Логистика"] * 52 + ["Робототехника"] * 38 + [""] * 2 + [None] * (size - 92)
    if mode == "solution":
        ProgramSolution.objects.bulk_create(
            [
                ProgramSolution(
                    program=program,
                    captain=leader,
                    status="submitted",
                    submitted_at=DEC20,
                    original_case_name=case,
                    submission_snapshot={},
                )
                for leader, case in zip(leaders, cases)
            ]
        )
    else:
        projects = Project.objects.bulk_create(
            [Project(leader=user, name=f"Проект {i}", draft=i % 2 == 0) for i, user in enumerate(leaders)]
        )
        PartnerProgramProject.objects.bulk_create(
            [
                PartnerProgramProject(
                    partner_program=program,
                    project=project,
                    submitted=True,
                    datetime_submitted=DEC20,
                    original_case_name=case,
                )
                for project, case in zip(projects, cases)
            ]
        )
    return program, users
