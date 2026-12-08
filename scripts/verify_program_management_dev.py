"""Verify team submission on one isolated DEV program with synthetic actors."""

import os
import re
import sys
from datetime import timedelta


def verify(key):
    from django.contrib.auth import get_user_model
    from django.db import transaction
    from django.urls import reverse
    from django.utils import timezone
    from rest_framework.test import APIClient

    from partner_programs.models import (
        PartnerProgram,
        PartnerProgramProject,
        ProgramRegistration,
    )
    from project_rates.models import Criteria, ProjectExpertAssignment, ProjectScore

    def request(actor, method, path, status, data=None, code=None):
        client = APIClient()
        client.force_authenticate(actor)
        params = {} if data is None else {"data": data, "format": "json"}
        response = getattr(client, method)(
            path, secure=True, HTTP_HOST="dev.procollab.ru", **params
        )
        if response.status_code != status or (code and response.data.get("code") != code):
            raise RuntimeError(
                f"{method} {path}: expected {status} {code or ''}, got {response.status_code}"
            )
        return response.data

    user_model = get_user_model()
    tag = f"qa-management-{key}"

    def person(role_key, role, **kwargs):
        return user_model.objects.create_user(
            email=f"{tag}-{role_key}@example.invalid",
            password=None,
            first_name="Приемка",
            last_name=role,
            birthday="1990-01-01",
            is_active=True,
            **kwargs,
        )

    with transaction.atomic():
        if PartnerProgram.objects.filter(tag=tag).exists():
            raise ValueError("This DEV fixture already exists.")
        organizer, captain, member, extra = (
            person(role_key, role)
            for role_key, role in (
                ("organizer", "Организатор"),
                ("captain", "Капитан"),
                ("teammate", "Команда"),
                ("participant", "Участник"),
            )
        )
        now = timezone.now()
        program = PartnerProgram.objects.create(
            name="[QA DEV] Командная сдача решения",
            tag=tag,
            description="Тестовая программа для проверки анкеты, команды и оценки.",
            city="Москва",
            draft=False,
            program_format="case_championship",
            solution_storage_mode="legacy_project",
            projects_availability="all_users",
            is_competitive=True,
            is_distributed_evaluation=True,
            required_evaluators=1,
            datetime_started=now - timedelta(days=1),
            datetime_registration_ends=now + timedelta(days=1),
            datetime_project_submission_ends=now + timedelta(days=2),
            datetime_evaluation_ends=now + timedelta(days=3),
            datetime_finished=now + timedelta(days=4),
        )
        program.managers.add(organizer)
        root = f"/programs/{program.pk}"
        form_url = reverse("partner_programs:management-project-form", args=[program.pk])
        request(captain, "get", form_url, 403)
        form = request(organizer, "get", form_url, 200)
        body = {
            "expected_updated_at": form["updated_at"],
            "expected_revision": form["revision"],
            "team_min_size": 67,
            "team_max_size": 5,
            "cases": ["Город"],
            "fields": [{"label": "Прототип", "field_type": "url", "options": []}],
        }
        error = request(organizer, "put", form_url, 400, body)
        if "team_max_size" not in error:
            raise RuntimeError("The invalid team range did not return a field error.")
        form = request(
            organizer,
            "put",
            form_url,
            200,
            {**body, "team_min_size": 2, "team_max_size": 2},
        )
        prototype = form["fields"][0]
        if not (prototype["is_required"] and prototype["is_visible"]):
            raise RuntimeError("The new submission field is not required and visible.")
        case = program.fields.get(name="case")
        request(
            organizer,
            "post",
            f"{root}/management/materials/",
            201,
            {
                "title": "Условия кейса",
                "url": "https://example.com/qa",
            },
        )

        field_id = "f" + "a" * 32
        schema = {
            "mode": "native",
            "fields": [
                {
                    "id": field_id,
                    "label": "Вариант участия",
                    "type": "select",
                    "help_text": "",
                    "required": True,
                    "source": "own",
                    "options": ["В команде"],
                    "allow_other": False,
                }
            ],
        }
        ProgramRegistration.objects.create(
            program=program, draft=schema, published=schema, published_version=1
        )
        request(None, "get", f"{root}/registration/", 200)
        for participant in (captain, member, extra):
            request(
                participant,
                "post",
                f"{root}/registration/",
                200,
                {
                    "version": 1,
                    "answers": {field_id: "В команде"},
                },
            )
        created = request(
            captain,
            "post",
            f"{root}/projects/apply/",
            201,
            {
                "project": {"name": "Команда Города"},
            },
        )
        link = PartnerProgramProject.objects.get(
            pk=created["program_link_id"], partner_program=program
        )
        project_url = f"/programs/partner-program-projects/{link.pk}"
        request(
            captain,
            "put",
            f"{project_url}/fields/",
            200,
            [
                {"field_id": case.pk, "value_text": "Город"},
                {
                    "field_id": prototype["id"],
                    "value_text": "https://example.com/prototype",
                },
            ],
        )
        pending = request(
            captain,
            "post",
            "/invites/",
            201,
            {
                "project": link.project_id,
                "user": member.pk,
                "role": "Участник",
            },
        )
        request(captain, "post", f"{project_url}/submit/", 409, {}, "team_min_size")
        request(
            captain,
            "post",
            "/invites/",
            409,
            {
                "project": link.project_id,
                "user": extra.pk,
                "role": "Участник",
            },
            "team_max_size",
        )
        request(member, "post", f"/invites/{pending['id']}/accept/", 200, {})
        request(captain, "post", f"{project_url}/submit/", 200, {})
        link.refresh_from_db()
        if not link.submitted:
            raise RuntimeError("The submission was not persisted.")

        expert = person("expert", "Эксперт", user_type=user_model.EXPERT)
        expert.expert.programs.add(program)
        criterion = Criteria.objects.create(
            partner_program=program,
            name="Качество",
            type="int",
            min_value=0,
            max_value=10,
        )
        ProjectExpertAssignment.objects.create(
            partner_program=program, project=link.project, expert=expert.expert
        )
        request(expert, "get", "/evaluation/programs/?include=projects", 200)
        request(
            expert,
            "post",
            f"/rate-project/rate/{link.project_id}",
            201,
            [
                {
                    "criterion_id": criterion.pk,
                    "value": "8",
                }
            ],
        )
        if (
            ProjectScore.objects.get(
                criteria=criterion, project=link.project, user=expert
            ).value
            != "8"
        ):
            raise RuntimeError("The rating was not persisted.")
    return program.pk, link.project_id


def main():
    sys.path.insert(0, os.getcwd())
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "procollab.settings")
    import django

    django.setup()

    from django.conf import settings
    from django.db import connection

    key = os.environ.get("VERIFY_FIXTURE_KEY", "")
    if (
        connection.vendor != "postgresql"
        or settings.EXPERT_WORKSPACE_FRONTEND_URL != "https://dev.procollab.ru"
        or settings.PROGRAM_SOLUTIONS_ENABLED
        or os.environ.get("VERIFY_PHASE") != "verify_program_management"
        or os.environ.get("VERIFY_FIXTURE_APPLY") != "true"
        or not re.fullmatch(r"[a-z0-9-]{8,28}", key)
    ):
        raise ValueError("This fixture must be explicitly applied on DEV.")
    program, project = verify(key)
    sys.stdout.write(
        f"DEV_MANAGEMENT_QA program={program} project={project} team_size=2 score=8\n"
    )


if __name__ == "__main__":
    main()
