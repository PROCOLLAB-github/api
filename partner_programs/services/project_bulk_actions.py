"""Shared organizer actions for selections of legacy program-project links."""

import hashlib
import json

from django.core import signing
from django.db import transaction
from django.http import Http404
from rest_framework.exceptions import APIException, ValidationError

from partner_programs.models import PartnerProgram, PartnerProgramProject
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import managed_program, person_name
from partner_programs.services.project_case_drilldown import case_project_rows
from partner_programs.services.project_fields import mark_program_link_submitted
from partner_programs.services.project_manual_submission import PREVIEW_MAX_AGE, _summary
from project_rates import workspace
from projects.models import Project

MAX_PROJECTS = 10000
SALT = "organizer-project-bulk-v1"


class StaleBulkPreview(APIException):
    status_code = 409
    default_detail = "Данные изменились. Проверьте проекты и подтвердите действие заново."


def _legacy_program(program, *, write=False):
    if getattr(program, "solution_storage_mode", "legacy_project") == "solution":
        raise Http404("Эти действия доступны для проектов, связанных с программой.")
    if write and program.launch_managed and program.draft:
        raise Http404("Опубликуйте программу перед выполнением массового действия.")
    return program


def selection(program, filters):
    _legacy_program(program)
    field = get_program_case_field(program)
    rows = list(
        case_project_rows(program, field=field, selection=filters).values(
            "pk", "project_id", "case_name", "submitted", "project__draft"
        )[: MAX_PROJECTS + 1]
    )
    if len(rows) > MAX_PROJECTS:
        raise ValidationError(
            {"detail": "Уточните фильтр. За один раз можно выбрать до 10 000 проектов."}
        )
    return {
        "ids": [row["pk"] for row in rows],
        "total_count": len(rows),
        "projects": [
            {
                "id": row["pk"],
                "project_id": row["project_id"],
                "case_name": row["case_name"],
                "submitted": row["submitted"],
                "draft": row["project__draft"],
            }
            for row in rows
        ],
    }


def _links(program, ids):
    links = list(
        program.program_projects.filter(pk__in=ids)
        .select_related("project")
        .order_by("pk")
    )
    if len(links) != len(ids):
        raise Http404("Один или несколько проектов не найдены в этой программе.")
    return links


def _assignment_projects(program, links):
    if not program.is_competitive:
        raise ValidationError({"detail": "В программе нет конкурсного оценивания."})
    if any(link.project.draft for link in links):
        raise ValidationError({"detail": "В выборе есть черновики проектов."})
    if any(not link.submitted for link in links):
        raise ValidationError({"detail": "В выборе есть проекты без сданного решения."})
    project_ids = {link.project_id for link in links}
    projects = [
        project
        for project in workspace.distribution_projects(program)
        if project["id"] in project_ids
    ]
    if len(projects) != len(links):
        raise ValidationError(
            {"detail": "Выберите доступные для оценки проекты этой программы."}
        )
    if len({project["case_name"] for project in projects}) != 1:
        raise ValidationError(
            {"detail": "Для массового назначения выберите проекты одного кейса."}
        )
    return projects


def assignment_project_id(program_id, actor, link_id):
    program = _legacy_program(managed_program(program_id, actor), write=True)
    links = _links(program, [link_id])
    return _assignment_projects(program, links)[0]["id"]


def assignment_experts(program_id, actor, ids):
    program = _legacy_program(managed_program(program_id, actor), write=True)
    links = _links(program, ids)
    projects = _assignment_projects(program, links)
    scopes = {scope.expert_id: scope for scope in program.expert_case_scopes.all()}
    experts = []
    for expert in workspace.expert_rows(program):
        try:
            for project in projects:
                if any(row["expert_id"] == expert.pk for row in project["experts"]):
                    continue
                workspace.validate_project_assignment(
                    project, user_id=expert.user_id, scope=scopes.get(expert.pk)
                )
        except ValidationError:
            continue
        experts.append(
            {
                "id": expert.pk,
                "name": person_name(expert.user),
                "email": expert.user.email,
            }
        )
    return {"experts": experts}


def _inspect(program, links, data, *, lock=False):
    items = [
        {"id": link.pk, "name": link.project.name or "Проект без названия", "errors": []}
        for link in links
    ]
    result = {
        "items": items,
        "ready_count": 0,
        "already_submitted_count": 0,
        "after_deadline": False,
        "can_apply": False,
    }
    if data["action"] == "assign":
        state = workspace.revision(program)
        _assignment_projects(program, links)
        additions, removals = workspace.plan_project_experts(
            program,
            {
                "project_ids": [link.project_id for link in links],
                "expert_ids": data["expert_ids"],
                "mode": "add",
            },
        )
        result["ready_count"] = len(additions)
        result["can_apply"] = bool(additions)
        return result, state, (additions, removals)

    states = []
    ready = []
    for link, item in zip(links, items):
        summary, state = _summary(program, link, lock=lock)
        states.append([link.pk, link.submitted, str(link.datetime_submitted), state])
        item["errors"] = summary["errors"]
        if link.submitted:
            result["already_submitted_count"] += 1
        elif summary["can_submit"]:
            ready.append(link)
            result["after_deadline"] |= summary["after_deadline"]
    result["ready_count"] = len(ready)
    result["can_apply"] = bool(ready) and not any(item["errors"] for item in items)
    return result, states, ready


def _proof(program, actor, data, state):
    payload = [
        program.pk,
        actor.pk,
        data["action"],
        data["ids"],
        data.get("expert_ids", []),
        state,
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def preview(program_id, actor, data):
    program = _legacy_program(managed_program(program_id, actor), write=True)
    links = _links(program, data["ids"])
    result, state, _ = _inspect(program, links, data)
    result["preview_token"] = (
        signing.dumps(_proof(program, actor, data, state), salt=SALT)
        if result["can_apply"]
        else None
    )
    return result


@transaction.atomic
def apply(program_id, actor, data):
    program = _legacy_program(managed_program(program_id, actor), write=True)
    references = _links(program, data["ids"])
    project_ids = sorted({link.project_id for link in references})
    # Team and answer mutations lock Project -> Program -> Link -> definitions.
    list(
        Project.objects.select_for_update(no_key=True)
        .filter(pk__in=project_ids)
        .order_by("pk")
    )
    program_ids = set(
        PartnerProgramProject.objects.filter(project_id__in=project_ids).values_list(
            "partner_program_id", flat=True
        )
    ) | {program_id}
    list(
        PartnerProgram.objects.select_for_update()
        .filter(pk__in=program_ids)
        .order_by("pk")
    )
    program = _legacy_program(managed_program(program_id, actor), write=True)
    locked_links = list(
        program.program_projects.select_for_update()
        .filter(pk__in=data["ids"])
        .order_by("pk")
        .values_list("pk", "project_id")
    )
    if locked_links != [(link.pk, link.project_id) for link in references]:
        raise StaleBulkPreview()
    links = _links(program, data["ids"])
    list(program.fields.select_for_update().order_by("pk"))
    try:
        proof = signing.loads(data["preview_token"], salt=SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature as exc:
        raise StaleBulkPreview() from exc
    try:
        result, state, changes = _inspect(program, links, data, lock=True)
    except (ValidationError, workspace.WorkspaceConflict) as exc:
        raise StaleBulkPreview() from exc
    if proof != _proof(program, actor, data, state) or not result["can_apply"]:
        raise StaleBulkPreview()
    if data["action"] == "submit":
        for link in changes:
            link.partner_program = program
            mark_program_link_submitted(link)
    else:
        workspace.write_project_expert_plan(program, *changes)
    return {
        "changed_count": result["ready_count"],
        "already_submitted_count": result["already_submitted_count"],
    }
