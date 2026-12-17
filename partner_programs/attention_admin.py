"""Действия организатора по спискам аналитики в Django-админке."""

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.template.response import TemplateResponse
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import ValidationError

from partner_programs.serializers.attention_actions import (
    CATEGORIES,
    AttentionActionSerializer,
    AttentionRecipientConfirmationSerializer,
)
from partner_programs.serializers.project_analytics_attention import participant_name
from partner_programs.services.analytics_actions_support import managed_program
from partner_programs.services.attention_actions import (
    LABELS,
    confirm_reminder,
    export_attention,
    export_case_summary,
    preview_reminder,
    selected_rows,
    source_id,
)
from partner_programs.services.evaluation_access import is_evaluation_manager


def validated_data(serializer_class, data, error):
    serializer = serializer_class(data=data)
    if not serializer.is_valid():
        raise ValidationError({"detail": error})
    return serializer.validated_data


def display_rows(program, category, payload):
    for row in selected_rows(program, category, payload):
        row_id = source_id(row, category)
        if category == "projects-awaiting-evaluation":
            yield {"id": row_id, "name": row.project.name, "has_assignments": bool(row.assignments_total)}
        else:
            yield {
                "id": row_id,
                "name": participant_name(row_id, row["user__first_name"], row["user__last_name"]),
            }


def excel_download(content, filename):
    response = HttpResponse(
        content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    return response


@require_http_methods(["GET", "POST"])
def program_attention_page(request, object_id, *, model_admin):
    program = model_admin.get_object(request, str(object_id))
    if program is None:
        raise Http404
    if not (
        is_evaluation_manager(request.user, program)
        and model_admin.has_change_permission(request, program)
    ):
        raise PermissionDenied
    program = managed_program(program.pk, request.user)
    params = request.POST if request.method == "POST" else request.GET
    category = params.get("category", CATEGORIES[0])
    if category not in CATEGORIES:
        raise Http404
    context = {
        **model_admin.admin_site.each_context(request),
        "title": "Требует внимания",
        "opts": model_admin.model._meta,
        "program": program,
        "categories": [(key, LABELS[key]) for key in CATEGORIES],
        "category": category,
        "search": params.get("search", ""),
    }
    action = params.get("action") if request.method == "POST" else None
    require_all_assigned = category == "projects-awaiting-evaluation"
    reminders_applicable = category == "participants-without-visit" or (
        require_all_assigned and program.is_distributed_evaluation
    )
    status = 200
    try:
        if request.method == "GET" and params.get("export") == "cases":
            if program.solution_storage_mode == "solution":
                raise Http404
            return excel_download(export_case_summary(program), f"program-{program.pk}-cases.xlsx")
        if action in ("preview", "confirm") and not reminders_applicable:
            raise ValidationError({"detail": "Для этого списка доступна только выгрузка."})
        if action == "confirm":
            excluded = params.getlist("excluded_recipient_ids")
            confirmation = validated_data(
                AttentionRecipientConfirmationSerializer,
                {
                    "token": params.get("exclusion_token" if excluded else "token"),
                    "excluded_recipient_ids": excluded,
                },
                "Проверьте список получателей и обновите предпросмотр.",
            )
            context["result"] = confirm_reminder(
                program, category, request.user, **confirmation, require_all_assigned=require_all_assigned
            )
        elif action in ("preview", "export"):
            mode = params.get("mode")
            checked = params.getlist("row_ids")
            payload = validated_data(
                AttentionActionSerializer,
                {
                    "search": context["search"],
                    "selection": {
                        "mode": mode,
                        "ids": checked if mode == "selected" else [],
                        "excluded_ids": checked if mode == "all" else [],
                    },
                },
                "Проверьте режим выбора, отмеченные строки и поисковый запрос.",
            )
            if action == "export":
                return excel_download(export_attention(program, category, payload), "attention.xlsx")
            context["preview"] = preview_reminder(
                program, category, request.user, payload, require_all_assigned=require_all_assigned
            )
        elif request.method == "GET":
            payload = validated_data(
                AttentionActionSerializer,
                {"search": context["search"], "selection": {"mode": "all"}},
                "Введите поисковый запрос длиной до 200 символов.",
            )
            context["search"] = payload["search"]
            context["rows"] = list(display_rows(program, category, payload))
            context["can_preview"] = reminders_applicable and (
                category == "participants-without-visit"
                or any(row["has_assignments"] for row in context["rows"])
            )
        else:
            raise Http404
    except ValidationError as error:
        fallback = "Проверьте выбранные строки или получателей и повторите действие."
        context["error"] = (
            error.detail.get("detail", fallback) if isinstance(error.detail, dict) else fallback
        )
        status = 400
    response = TemplateResponse(
        request, "partner_programs/admin/program_attention.html", context, status=status
    )
    response["Cache-Control"] = "private, no-store"
    return response
