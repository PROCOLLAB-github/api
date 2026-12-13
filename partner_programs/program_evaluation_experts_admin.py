from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from partner_programs.services.evaluation_access import managed_program
from project_rates import workspace, workspace_allocation
from project_rates.roster_excel import filter_experts, roster_excel_response
from project_rates.workspace_views import (
    AllocationApplyWrite,
    AllocationWrite,
    CaseScopeWrite,
    ExpertInvitationWrite,
    ExpertRosterQuery,
    ExpertsBulkWrite,
    ProjectExpertsWrite,
    QuotaPreviewWrite,
    QuotaWrite,
    validated,
)

STATUSES = {
    "joined": "В программе",
    "pending": "Ожидает принятия",
    "expired": "Истекло",
    "revoked": "Отозвано",
}
DELIVERY_STATUSES = {
    "queued": "В очереди",
    "sent": "Отправлено",
    "failed": "Ошибка отправки",
}
INVITATION_ACTIONS = {
    "resend": (workspace.resend, "Приглашение поставлено в очередь."),
    "revoke": (workspace.revoke, "Приглашение отозвано."),
}


def _show_api_error(detail):
    if isinstance(detail, dict):
        return (
            _show_api_error(detail["detail"])
            if "detail" in detail
            else " ".join(map(_show_api_error, detail.values()))
        )
    if isinstance(detail, list):
        return " ".join(map(_show_api_error, detail))
    return str(detail)


def _allocation_preview(request, program):
    payload = {
        "expert_ids": request.POST.getlist("expert_id"),
        "revision": request.POST.get("revision", ""),
    }
    project_ids = request.POST.getlist("allocation_project_id")
    if project_ids:
        payload["project_ids"] = project_ids
    pool_cases = request.POST.getlist("pool_case")
    if pool_cases:
        pools = []
        for index, key in enumerate(pool_cases):
            if key != "without_case" and not key.startswith("case:"):
                raise ValidationError("Проверьте выбранные кейсы распределения.")
            pools.append(
                {
                    "case_name": None if key == "without_case" else key[5:],
                    "expert_ids": request.POST.getlist(f"pool_members_{index}"),
                }
            )
        payload["case_pools"] = pools
        payload["expert_ids"] = sorted(
            {expert for row in pools for expert in row["expert_ids"]}
        )
    override_projects = request.POST.getlist("override_project_id")
    if override_projects:
        payload["assignment_overrides"] = [
            {
                "project_id": project_id,
                "expert_ids": request.POST.getlist(f"override_members_{project_id}"),
            }
            for project_id in override_projects
        ]
    previous_plan_token = request.POST.get("previous_plan_token")
    if previous_plan_token:
        payload["previous_plan_token"] = previous_plan_token
    data = validated(AllocationWrite, payload)
    plan = workspace_allocation.preview_allocation(program.pk, request.user, data)
    return {
        **plan,
        "expert_ids": data["expert_ids"],
        "project_ids": data.get("project_ids", []),
        "case_pools": data.get("case_pools", []),
        "assignment_overrides": data.get("assignment_overrides", []),
    }


def _quota_preview(request, program):
    data = validated(
        QuotaPreviewWrite,
        {"required_evaluators": request.POST.get("required_evaluators", "")},
    )
    return workspace_allocation.preview_quota(
        program.pk, request.user, data["required_evaluators"]
    )


def _roster_bulk_payload(post, action):
    return validated(
        ExpertsBulkWrite,
        {
            "action": action,
            "expert_ids": post.getlist("selected_expert"),
            "invitation_ids": post.getlist("selected_invitation"),
            **_case_scope_payload(post),
        },
    )


def _bulk_revoke_preview(request, program):
    data = _roster_bulk_payload(request.POST, "revoke")
    return {
        "revision": data["revision"],
        "invitations": workspace.preview_bulk_revoke(program.pk, request.user, data),
    }


PREVIEW_ACTIONS = {
    "preview-bulk-revoke": ("bulk_revoke_preview", _bulk_revoke_preview),
    "preview-allocation": ("allocation_preview", _allocation_preview),
    "preview-quota": ("quota_preview", _quota_preview),
}


def _pool_forms(projects, experts, plan):
    selected = {
        row["case_name"]: set(row["expert_ids"])
        for row in (plan or {}).get("case_pools", [])
    }
    default_ids = set(
        plan["expert_ids"] if plan else [expert["id"] for expert in experts]
    )
    return [
        {
            "case_name": name,
            "experts": [
                {**expert, "checked": expert["id"] in selected.get(name, default_ids)}
                for expert in experts
                if expert["all_cases"] or name in expert["case_names"]
            ],
        }
        for name in dict.fromkeys(project["case_name"] for project in projects)
    ]


def _allocation_projects(projects, experts, plan):
    if not plan:
        return []
    chosen = {}
    for entry in plan["assignments"]:
        chosen.setdefault(entry["project_id"], set()).add(entry["expert_id"])
    shortages = {entry["project_id"] for entry in plan["shortages"]}
    pools = {row["case_name"]: set(row["expert_ids"]) for row in plan["case_pools"]}
    default_ids = set(plan["expert_ids"])
    rows = []
    for project in projects:
        project_id = project["id"]
        if project_id not in chosen and project_id not in shortages:
            continue
        case_name = project["case_name"]
        selected = chosen.get(project_id, set())
        allowed = pools.get(case_name, set()) if pools else default_ids
        existing = {expert["expert_id"] for expert in project["experts"]}
        team = {project["leader_id"], *project["team_user_ids"]}
        rows.append(
            {
                **project,
                "candidates": [
                    {**expert, "checked": expert["id"] in selected}
                    for expert in experts
                    if expert["id"] in allowed
                    and expert["id"] not in existing
                    and expert["user_id"] not in team
                    and (expert["all_cases"] or case_name in expert["case_names"])
                ],
            }
        )
    return rows


def _case_scope_payload(post, *, include_revision=True):
    mode = post.get("scope", "all")
    if mode not in ("all", "selected"):
        raise ValidationError("Выберите область кейсов.")
    cases = []
    for value in post.getlist("case"):
        if value == "without_case":
            cases.append(None)
        elif value.startswith("case:"):
            cases.append(value[5:])
        else:
            raise ValidationError("Выберите кейсы этой программы.")
    data = {"all_cases": mode == "all", "case_names": cases}
    if include_revision:
        data["revision"] = post.get("revision", "")
    return data


def _save_expert_action(request, program):
    action = request.POST.get("action")
    if action == "invite":
        data = validated(
            ExpertInvitationWrite,
            {
                "email": request.POST.get("email", ""),
                **_case_scope_payload(request.POST, include_revision=False),
            },
        )
        workspace.invite(
            program.pk,
            request.user,
            data["email"],
            scope={"all_cases": data["all_cases"], "case_names": data["case_names"]},
        )
        return "Приглашение поставлено в очередь."
    if action in ("expert-cases", "invitation-cases"):
        key = "expert_id" if action == "expert-cases" else "invitation_id"
        row_id = request.POST.get(key, "")
        if not row_id.isdecimal():
            raise ValidationError("Выберите эксперта или приглашение.")
        command = (
            workspace.save_case_scope
            if action == "expert-cases"
            else workspace.save_invitation_case_scope
        )
        data = validated(CaseScopeWrite, _case_scope_payload(request.POST))
        command(program.pk, request.user, int(row_id), data)
        return "Кейсы эксперта сохранены."
    if action in ("bulk-cases", "bulk-resend", "bulk-revoke"):
        data = _roster_bulk_payload(request.POST, action.removeprefix("bulk-"))
        workspace.bulk_experts(program.pk, request.user, data)
        return {
            "bulk-cases": "Кейсы выбранных экспертов сохранены.",
            "bulk-resend": "Выбранные приглашения переданы на отправку.",
            "bulk-revoke": "Выбранные приглашения отозваны.",
        }[action]
    if action == "assign":
        data = validated(
            ProjectExpertsWrite,
            {
                "revision": request.POST.get("revision", ""),
                "project_ids": [request.POST.get("project_id")],
                "expert_ids": request.POST.getlist("expert_id"),
                "mode": "replace",
            },
        )
        workspace.save_project_experts(program.pk, request.user, data)
        return "Назначения сохранены."
    if action == "apply-allocation":
        data = validated(
            AllocationApplyWrite, {"plan_token": request.POST.get("plan_token", "")}
        )
        workspace_allocation.apply_allocation(
            program.pk, request.user, data["plan_token"]
        )
        return "Распределение сохранено."
    if action == "save-quota":
        data = validated(
            QuotaWrite,
            {
                "revision": request.POST.get("revision", ""),
                "required_evaluators": request.POST.get("required_evaluators", ""),
            },
        )
        workspace_allocation.save_quota(program.pk, request.user, data)
        return "Квота сохранена."
    if action not in INVITATION_ACTIONS:
        return None
    invitation_id = request.POST.get("invitation_id", "")
    if not invitation_id.isdecimal():
        return None
    command, success = INVITATION_ACTIONS[action]
    command(program.pk, request.user, int(invitation_id))
    return success


@require_http_methods(["GET", "POST"])
def program_experts_page(request, object_id, *, admin_site=admin.site):
    try:
        program = managed_program(object_id, request.user)
    except PermissionDenied as error:
        raise DjangoPermissionDenied(error.detail) from error

    request.current_app = admin_site.name
    page_url = reverse(
        "admin:program_evaluation_experts", args=[program.pk], current_app=admin_site.name
    )
    selection = request.POST.get("project_id", request.GET.get("project", ""))
    status = 200
    previews = {}
    try:
        roster_filters = validated(ExpertRosterQuery, request.GET)
    except ValidationError as error:
        messages.error(request, _show_api_error(error.detail))
        roster_filters, status = {"q": "", "status": "all"}, 400
    if (
        request.method == "GET"
        and request.GET.get("action") == "export"
        and status == 200
    ):
        return roster_excel_response(program, roster_filters)
    if request.method == "POST":
        preview = PREVIEW_ACTIONS.get(request.POST.get("action"))
        success = None
        try:
            if preview:
                key, preview_handler = preview
                previews[key] = preview_handler(request, program)
            else:
                success = _save_expert_action(request, program)
        except PermissionDenied as denied:
            raise DjangoPermissionDenied(denied.detail) from denied
        except APIException as error:
            messages.error(request, _show_api_error(error.detail))
            status = error.status_code
        else:
            if success is None and not preview:
                return HttpResponseBadRequest("Выберите действие с экспертами.")
            if success is not None:
                messages.success(request, success)
                return redirect(
                    f"{page_url}?project={selection}"
                    if selection.isdecimal()
                    else page_url
                )

    data = workspace.workspace_data(program)
    selected = next(
        (item for item in data["projects"] if str(item["id"]) == selection), None
    )
    experts = [row for row in data["experts"] if row["status"] == "joined"]
    expert_selection = request.GET.get("assigned_expert", "")
    selected_expert = next(
        (row for row in experts if str(row["id"]) == expert_selection), None
    )
    expert_projects = (
        [
            {"project": project, "assignment": assignment}
            for project in data["projects"]
            for assignment in project["experts"]
            if assignment["expert_id"] == selected_expert["id"]
        ]
        if selected_expert
        else []
    )
    allocation_experts = [row for row in experts if not row["is_organizer"]]
    allocation_preview = previews.get("allocation_preview")
    assigned = (
        {item["expert_id"]: item for item in selected["experts"]} if selected else {}
    )
    if selected:
        case_name = selected["case_name"]
        team = {selected["leader_id"], *selected["team_user_ids"]}
        candidates = []
        for expert in experts:
            entry = assigned.get(expert["id"])
            outside_case = (
                not expert["all_cases"] and case_name not in expert["case_names"]
            )
            own_team = expert["user_id"] in team
            candidates.append(
                {
                    **expert,
                    "checked": entry is not None,
                    "protected": entry["protected"] if entry else False,
                    "outside_case": outside_case,
                    "own_team": own_team,
                    "unavailable": entry is None and (own_team or outside_case),
                }
            )
        candidates.extend(
            {
                "id": pk,
                "name": entry["name"],
                "checked": True,
                "protected": entry["protected"],
            }
            for pk, entry in assigned.items()
            if not any(row["id"] == pk for row in experts)
        )
    else:
        candidates = []
    return render(
        request,
        "partner_programs/admin/program_evaluation_experts.html",
        {
            **admin_site.each_context(request),
            "title": "Эксперты и назначения",
            "program": program,
            "workspace": data,
            "roster_filters": roster_filters,
            "roster_statuses": STATUSES,
            **previews,
            "allocation_experts": allocation_experts,
            "allocation_pools": _pool_forms(
                data["projects"], allocation_experts, allocation_preview
            ),
            "allocation_projects": _allocation_projects(
                data["projects"], allocation_experts, allocation_preview
            ),
            "selected_project": selected,
            "selected_expert": selected_expert,
            "expert_projects": expert_projects,
            "candidates": candidates,
            "experts": [
                {
                    **row,
                    "status_label": STATUSES[row["status"]],
                    "delivery_label": DELIVERY_STATUSES.get(
                        row.get("delivery_status"), ""
                    ),
                }
                for row in filter_experts(data["experts"], **roster_filters)
            ],
        },
        status=status,
    )
