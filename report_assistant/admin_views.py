import json

from django.conf import settings
from django.contrib import admin
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import path, reverse
from django.utils.html import format_html
from django.views.decorators.cache import never_cache

from . import service
from .errors import ReportError

ADMIN_NAME = "partner_programs_partnerprogram_reports"


def panel_url(pk):
    return reverse(f"admin:{ADMIN_NAME}", args=[pk])


class ReportAdminMixin:
    def get_urls(self):
        protected = self.admin_site.admin_view(never_cache(self.report_view))
        return [
            path("<int:object_id>/reports/", protected, name=ADMIN_NAME),
            path("<int:object_id>/reports/<uuid:result_id>/excel/", protected, name=ADMIN_NAME + "_excel"),
        ] + super().get_urls()

    def get_list_display(self, request):
        columns = super().get_list_display(request)
        if not settings.REPORT_ASSISTANT_ENABLED:
            return columns

        @admin.display(description="Отчеты")
        def reports(program):
            if (
                program.solution_storage_mode == "solution"
                and not settings.PROGRAM_SOLUTIONS_ENABLED
                or not any(user.pk == request.user.pk for user in program.managers.all())
            ):
                return ""
            return format_html('<a href="{}">Отчеты</a>', panel_url(program.pk))

        return (*columns, reports)

    def reports_link(self, request, object_id):
        if service.programs_for(request.user).filter(pk=object_id).exists():
            return panel_url(object_id)
        return None

    def report_view(self, request, object_id, result_id=None):
        try:
            program = service.require_program(request.user, object_id)
            if not self.has_view_or_change_permission(request, program):
                raise ReportError(service.DENIED, 403)
            if result_id and request.method == "GET":
                return service.download(request.user, object_id, result_id, "admin")
            if not result_id and request.method == "POST":
                if request.content_type != "application/json" or len(request.body) > 16000:
                    raise ReportError("Некорректный запрос.")
                try:
                    data = json.loads(request.body)
                except (ValueError, RecursionError):
                    raise ReportError("Некорректный запрос.") from None
                return JsonResponse(service.ask(request.user, object_id, data, "admin"))
            if result_id or request.method != "GET":
                raise ReportError("Недоступное действие.", 405)
            if request.GET.get("access") == "1":
                return JsonResponse({"allowed": True})
            options = service.program_list(request.user)
            return render(
                request,
                "partner_programs/admin/reports.html",
                {
                    **self.admin_site.each_context(request),
                    "title": "Отчеты",
                    "opts": self.model._meta,
                    "program": program,
                    "choices": [{**item, "url": panel_url(item["id"])} for item in options["programs"]],
                    "local_mode": options["mode"] == "local",
                },
            )
        except ReportError as error:
            return JsonResponse({"detail": error.detail}, status=error.status)
