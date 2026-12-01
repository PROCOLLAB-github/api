from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException, PermissionDenied

from partner_programs.services.evaluation_access import managed_program
from project_rates import workspace
from project_rates.workspace_views import (
    ExpertInvitationWrite,
    ProjectExpertsWrite,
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


def _save_expert_action(request, program):
    action = request.POST.get("action")
    if action == "invite":
        selected = request.POST.getlist("case")
        data = validated(
            ExpertInvitationWrite,
            {
                "email": request.POST.get("email", ""),
                "all_cases": request.POST.get("scope") != "selected",
                "case_names": [
                    item[5:] if item.startswith("case:") else None for item in selected
                ],
            },
        )
        workspace.invite(
            program.pk,
            request.user,
            data["email"],
            scope={"all_cases": data["all_cases"], "case_names": data["case_names"]},
        )
        return "Приглашение поставлено в очередь."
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
    if request.method == "POST":
        try:
            success = _save_expert_action(request, program)
        except PermissionDenied as denied:
            raise DjangoPermissionDenied(denied.detail) from denied
        except APIException as error:
            messages.error(request, _show_api_error(error.detail))
            status = error.status_code
        else:
            if success is None:
                return HttpResponseBadRequest("Выберите действие с экспертами.")
            messages.success(request, success)
            return redirect(
                f"{page_url}?project={selection}" if selection.isdecimal() else page_url
            )

    data = workspace.workspace_data(program)
    selected = next(
        (item for item in data["projects"] if str(item["id"]) == selection), None
    )
    experts = [row for row in data["experts"] if row["status"] == "joined"]
    assigned = (
        {item["expert_id"]: item for item in selected["experts"]} if selected else {}
    )
    if selected:
        candidates = [
            {
                **expert,
                "checked": expert["id"] in assigned,
                "protected": assigned.get(expert["id"], {}).get("protected", False),
            }
            for expert in experts
        ]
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
            "selected_project": selected,
            "candidates": candidates,
            "experts": [
                {
                    **row,
                    "status_label": STATUSES[row["status"]],
                    "delivery_label": DELIVERY_STATUSES.get(
                        row.get("delivery_status"), ""
                    ),
                }
                for row in data["experts"]
            ],
        },
        status=status,
    )
