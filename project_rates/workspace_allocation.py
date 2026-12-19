"""Plan and apply additive expert assignments for production program projects."""

import hashlib
from collections import Counter, defaultdict

from django.core import signing
from django.db import transaction
from rest_framework.exceptions import ValidationError

from partner_programs.services.evaluation_access import managed_program, person_name
from project_rates.allocation_alternatives import alternative_pairs
from project_rates.models import ProjectExpertAssignment
from project_rates.workspace import (
    WorkspaceConflict,
    assignment_snapshot,
    check_assignment_limit,
    check_revision,
    distribution_projects,
    eligible,
    evaluation_links,
    expert_rows,
    program_cases,
    revision,
    target,
    unavailable_projects,
    workspace_data,
)


ALLOCATION_SALT = "program-project-expert-allocation"
PLAN_MAX_AGE_SECONDS = 900


@transaction.atomic
def preview_allocation(program_id, user, data):
    program = managed_program(program_id, user, lock=True)
    return _allocation(program, data)


def _allocation(program, data):
    rev = (
        check_revision(program, data["revision"])
        if "revision" in data
        else revision(program)
    )
    all_experts = expert_rows(program)
    selected = set(data["expert_ids"])
    if (not selected and "case_pools" not in data) or selected - {
        e.pk for e in all_experts
    }:
        raise ValidationError("Выберите активных экспертов этой программы.")
    organizers = {e.pk for e in all_experts if e.is_organizer}
    scopes = {s.expert_id: s for s in program.expert_case_scopes.all()}
    pools = None
    if "case_pools" in data:
        pools = {}
        valid_cases = {None, *program_cases(program)}
        for pool in data["case_pools"]:
            name = pool["case_name"]
            members = set(pool["expert_ids"]) - organizers
            if name in pools or name not in valid_cases:
                raise ValidationError("Проверьте список кейсов распределения.")
            if members - selected or any(
                not eligible(scopes.get(eid), name) for eid in members
            ):
                raise ValidationError("Выберите подходящих экспертов для каждого кейса.")
            pools[name] = members
    experts = [e for e in all_experts if e.pk in selected and e.pk not in organizers]
    assignments = assignment_snapshot(program, exclude_drafts=True)
    projects = distribution_projects(program, assignments)
    excluded = (
        unavailable_projects(evaluation_links(program))
        if "project_ids" not in data
        else []
    )
    if "project_ids" in data:
        ids = set(data["project_ids"])
        if ids - {project["id"] for project in projects}:
            raise ValidationError("Выберите доступные для оценки проекты этой программы.")
        projects = [project for project in projects if project["id"] in ids]
    present = {(a.project_id, a.expert_id) for a in assignments}
    counts = Counter(a.project_id for a in assignments)
    remaining = Counter(a.expert_id for a in assignments if not a.is_completed)
    before = remaining.copy()
    assigned_before = Counter(a.expert_id for a in assignments)
    overrides = {}
    project_ids = {project["id"] for project in projects}
    for row in data.get("assignment_overrides", []):
        pid, ids = row["project_id"], row["expert_ids"]
        if pid not in project_ids or pid in overrides or len(set(ids)) != len(ids):
            raise ValidationError("Проверьте проекты и экспертов в предпросмотре.")
        overrides[pid] = set(ids)
    seed = data.get("seed")
    additions, shortages, candidate_ids = [], [], {}
    for project in projects:
        project_id = project["id"]
        case_name = project["case_name"]
        team = {project["leader_id"], *project["team_user_ids"]}
        needed = max(0, target(program) - counts[project_id])
        candidates = [
            expert
            for expert in experts
            if (project_id, expert.pk) not in present
            and expert.user_id not in team
            and eligible(scopes.get(expert.pk), case_name)
            and (pools is None or expert.pk in pools.get(case_name, set()))
        ]
        candidates.sort(
            key=lambda e: (
                remaining[e.pk],
                (
                    e.pk
                    if seed is None
                    else hashlib.sha256(
                        ":".join(map(str, (seed, project_id, e.pk))).encode()
                    ).digest()
                ),
            )
        )
        candidate_ids[project_id] = {e.pk for e in candidates}
        if project_id in overrides:
            chosen = overrides[project_id]
            if chosen - {e.pk for e in candidates} or len(chosen) > needed:
                raise ValidationError(
                    "Выберите доступных экспертов в пределах числа оценок проекта."
                )
            proposed = [e for e in candidates if e.pk in chosen]
        else:
            proposed = candidates[:needed]
        for expert in proposed:
            additions.append(
                {
                    "project_id": project_id,
                    "project_name": project["name"],
                    "expert_id": expert.pk,
                    "expert_name": person_name(expert.user),
                    "case_name": case_name,
                }
            )
            remaining[expert.pk] += 1
        if len(proposed) < needed:
            shortages.append(
                {
                    "project_id": project_id,
                    "project_name": project["name"],
                    "missing": needed - len(proposed),
                    "case_name": case_name,
                }
            )
    if "previous_plan_token" in data:
        if overrides:
            raise ValidationError("Обновите предпросмотр после изменения состава.")
        try:
            previous = signing.loads(
                data["previous_plan_token"],
                salt=ALLOCATION_SALT,
                max_age=PLAN_MAX_AGE_SECONDS,
            )
        except signing.BadSignature:
            raise WorkspaceConflict("stale_plan", "Предпросмотр устарел. Обновите его.")
        if previous.get("program_id") != program.pk:
            raise ValidationError("План принадлежит другой программе.")
        check_revision(program, previous["revision"])
        previous_pairs = {
            (a["project_id"], a["expert_id"]) for a in previous["additions"]
        }
        grouped = defaultdict(set)
        for pid, eid in previous_pairs:
            grouped[pid].add(eid)
        if (
            set(grouped) - set(candidate_ids)
            or previous.get("has_shortages")
            or any(
                grouped[project["id"]] - candidate_ids[project["id"]]
                or len(grouped[project["id"]])
                != max(0, target(program) - counts[project["id"]])
                for project in projects
            )
        ):
            raise ValidationError(
                "Параметры распределения изменились. Обновите предпросмотр."
            )
        previous_load = before + Counter(eid for _, eid in previous_pairs)
        different = alternative_pairs(
            previous_pairs, candidate_ids, previous_load, seed or 0
        )
        if different is None:
            raise WorkspaceConflict(
                "no_alternative", "Другого сбалансированного варианта нет."
            )
        project_by_id = {project["id"]: project for project in projects}
        expert_by_id = {e.pk: e for e in experts}
        additions = [
            {
                "project_id": pid,
                "project_name": project_by_id[pid]["name"],
                "expert_id": eid,
                "expert_name": person_name(expert_by_id[eid].user),
                "case_name": project_by_id[pid]["case_name"],
            }
            for pid, eid in sorted(different)
        ]
        shortages = []
    pairs = {(a["project_id"], a["expert_id"]) for a in additions}
    added = Counter(eid for _, eid in pairs)
    remaining = before + added
    can_reroll = (
        not shortages and alternative_pairs(pairs, candidate_ids, remaining) is not None
    )
    token = signing.dumps(
        {
            "program_id": program.pk,
            "revision": rev,
            "has_shortages": bool(shortages),
            "additions": [
                {"project_id": a["project_id"], "expert_id": a["expert_id"]}
                for a in additions
            ],
        },
        salt=ALLOCATION_SALT,
        compress=True,
    )
    return {
        "revision": rev,
        "plan_token": token,
        "assignments": additions,
        "shortages": shortages,
        "unavailable_projects": excluded,
        "can_reroll": can_reroll,
        "load": [
            {
                "expert_id": e.pk,
                "name": person_name(e.user),
                "before": before[e.pk],
                "after": remaining[e.pk],
                "assigned_before": assigned_before[e.pk],
                "assigned_after": assigned_before[e.pk] + added[e.pk],
            }
            for e in all_experts
        ],
    }


@transaction.atomic
def apply_allocation(program_id, user, token):
    program = managed_program(program_id, user, lock=True)
    try:
        plan = signing.loads(token, salt=ALLOCATION_SALT, max_age=PLAN_MAX_AGE_SECONDS)
    except signing.BadSignature:
        raise WorkspaceConflict(
            "stale_plan", "Предпросмотр устарел. Рассчитайте распределение заново."
        )
    if plan.get("program_id") != program.pk:
        raise ValidationError("План принадлежит другой программе.")
    check_revision(program, plan["revision"])
    if plan.get("has_shortages"):
        raise WorkspaceConflict(
            "expert_shortage", "Не хватает экспертов. Измените параметры распределения."
        )
    check_assignment_limit(
        program, [(row["project_id"], row["expert_id"]) for row in plan["additions"]]
    )
    ProjectExpertAssignment.objects.bulk_create(
        [
            ProjectExpertAssignment(partner_program=program, **row)
            for row in plan["additions"]
        ],
        ignore_conflicts=True,
    )
    return workspace_data(program)


def _raised_scoring_limit(program, number):
    limit = program.max_project_rates
    return number if limit and number > limit else None


@transaction.atomic
def preview_quota(program_id, user, number):
    program = managed_program(program_id, user, lock=True)
    assignments = assignment_snapshot(program)
    completed = Counter(a.project_id for a in assignments if a.is_completed)
    counts = Counter(a.project_id for a in assignments)
    ids = {
        link.project_id for link in evaluation_links(program) if not link.project.draft
    }
    preview = {
        "revision": revision(program),
        "required_evaluators": number,
        "submitted_projects": len(ids),
        "projects_missing_experts": sum(counts[p] < number for p in ids),
        "ready_before": sum(completed[p] >= target(program) for p in ids),
        "ready_after": sum(completed[p] >= number for p in ids),
        "missing_assignments": sum(max(0, number - counts[p]) for p in ids),
        "surplus_assignments": sum(max(0, counts[p] - number) for p in ids),
    }
    raised_limit = _raised_scoring_limit(program, number)
    if raised_limit is not None:
        preview["max_project_rates_after"] = raised_limit
    return preview


@transaction.atomic
def save_quota(program_id, user, data):
    program = managed_program(program_id, user, lock=True)
    check_revision(program, data["revision"])
    number = data["required_evaluators"]
    raised_limit = _raised_scoring_limit(program, number)
    program.required_evaluators = number
    update_fields = ["required_evaluators", "datetime_updated"]
    if raised_limit is not None:
        program.max_project_rates = raised_limit
        update_fields.append("max_project_rates")
    program.save(update_fields=update_fields)
    return workspace_data(program)
