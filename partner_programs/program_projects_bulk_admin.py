from django.contrib import admin, messages
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import override
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from partner_programs.admin_publication import _error_text
from partner_programs.project_bulk_api import (
    ProjectBulkApplyInput,
    ProjectBulkIdsInput,
    ProjectBulkPreviewInput,
    validated,
)
from partner_programs.services import project_bulk_actions as service


@override("ru")
def program_projects_bulk_action(request, program, filters):
    post = request.POST
    action = post.get("action")
    step = post.get("step")
    target = request.get_full_path()
    context = {
        **admin.site.each_context(request),
        "title": "Назначить экспертов" if action == "assign" else "Сдать проекты",
        "target_url": target,
        "action": action,
    }
    status = 200
    try:
        if action not in {"submit", "assign"} or step not in {
            "start",
            "preview",
            "apply",
        }:
            raise ValidationError({"detail": "Выберите массовое действие."})
        if step == "start" and post.get("select_all") == "1":
            ids = service.selection(program, filters)["ids"]
        elif step == "start":
            ids = post.getlist("ids")
        else:
            ids = post.get("selection", "").split(",") if post.get("selection") else []
        ids = validated(ProjectBulkIdsInput, {"ids": ids})["ids"]
        if action == "assign" and step == "start" and len(ids) == 1:
            project_id = service.assignment_project_id(program.pk, request.user, ids[0])
            distribution_url = reverse(
                "admin:program_evaluation_experts", args=[program.pk]
            )
            return redirect(f"{distribution_url}?project={project_id}")
        context["selection"] = ",".join(map(str, ids))
        context["selected_count"] = len(ids)
        data = {"action": action, "ids": ids}
        if action == "assign" and step != "start":
            experts = post.getlist("expert_ids")
            if step == "apply":
                experts = post.get("expert_selection", "").split(",")
            data["expert_ids"] = experts
        if step == "apply":
            data = validated(
                ProjectBulkApplyInput,
                {
                    **data,
                    "preview_token": post.get("preview_token"),
                },
            )
            result = service.apply(program.pk, request.user, data)
            verb = "Новых назначений" if action == "assign" else "Сдано проектов"
            messages.success(request, f"{verb}: {result['changed_count']}.")
            return redirect(target)
        if action == "assign":
            context.update(service.assignment_experts(program.pk, request.user, ids))
        if action == "submit" or step == "preview":
            data = validated(ProjectBulkPreviewInput, data)
            context["chosen_experts"] = data.get("expert_ids", [])
            context["expert_selection"] = ",".join(map(str, context["chosen_experts"]))
            context["preview"] = service.preview(program.pk, request.user, data)
    except PermissionDenied as error:
        return HttpResponseForbidden(
            _error_text(error.detail), content_type="text/plain; charset=utf-8"
        )
    except Http404 as error:
        context["error"] = (
            str(error) or "Один или несколько проектов не найдены в этой программе."
        )
        status = 404
    except APIException as error:
        context["error"] = _error_text(error.detail)
        status = error.status_code
    return render(
        request,
        "partner_programs/admin/program_projects_bulk.html",
        context,
        status=status,
    )
