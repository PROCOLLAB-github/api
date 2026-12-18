from urllib.parse import urlencode

from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException, ValidationError

from partner_programs.admin_publication import _error_text, _russian_admin
from partner_programs.models import PartnerProgram
from partner_programs.services import participant_removal as service
from partner_programs.services.evaluation_access import is_evaluation_manager, managed_program
from partner_programs.solution_management_admin import solution_management_url

REMOVAL_URL = "admin:partner_programs_partnerprogramuserprofile_remove_registrations"
LIST_URL = "admin:partner_programs_partnerprogramuserprofile_changelist"


def _removal_url(program_id, ids):
    query = urlencode([("registration", pk) for pk in ids])
    return f"{reverse(REMOVAL_URL, args=[program_id])}?{query}"


class RegistrationRemovalAdminMixin:
    change_form_template = "partner_programs/admin/participant_change_form.html"

    def get_urls(self):
        return [
            path(
                "remove-registrations/<int:program_id>/",
                self.admin_site.admin_view(self.remove_registrations_view),
                name="partner_programs_partnerprogramuserprofile_remove_registrations",
            ),
            *super().get_urls(),
        ]

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def render_change_form(self, request, context, *args, obj=None, **kwargs):
        if obj and is_evaluation_manager(request.user, obj.partner_program):
            context["registration_removal_url"] = _removal_url(obj.partner_program_id, [obj.pk])
        return super().render_change_form(request, context, *args, obj=obj, **kwargs)

    def delete_view(self, request, object_id, extra_context=None):
        registration = get_object_or_404(self.get_queryset(request), pk=unquote(object_id))
        if not is_evaluation_manager(request.user, registration.partner_program):
            raise PermissionDenied("У вас нет доступа к удалению регистраций этой программы.")
        return redirect(_removal_url(registration.partner_program_id, [registration.pk]))

    @admin.action(description="Удалить выбранные регистрации…", permissions=["view", "change"])
    def preview_registration_removal(self, request, queryset):
        rows = list(
            queryset.order_by("pk").values_list("pk", "partner_program_id")[
                : service.MAX_REGISTRATIONS + 1
            ]
        )
        programs = {program_id for _, program_id in rows}
        if len(programs) != 1 or len(rows) > service.MAX_REGISTRATIONS:
            self.message_user(
                request,
                f"Выберите до {service.MAX_REGISTRATIONS} регистраций одной программы.",
                level=messages.ERROR,
            )
            return None
        program_id = programs.pop()
        ids = [pk for pk, _ in rows]
        # Large selections do not fit in the URL. Render the same preview
        # directly and submit ids with the signed proof in the POST body.
        if len(ids) > 25:
            return self._registration_removal(request, program_id, selection=ids)
        return redirect(_removal_url(program_id, ids))

    @method_decorator(_russian_admin)
    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def remove_registrations_view(self, request, program_id):
        return self._registration_removal(request, program_id)

    def _registration_removal(self, request, program_id, *, selection=None):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied("У вас нет доступа к регистрациям участников.")
        list_query = urlencode({"partner_program__id__exact": program_id})
        list_url = f"{reverse(LIST_URL)}?{list_query}"
        error, status, preview = "", 200, None
        try:
            values = selection or request.GET.getlist("registration") or request.POST.getlist("registration")
            try:
                ids = service.registration_ids([int(value) for value in values])
            except ValueError as exc:
                raise ValidationError({"detail": "Проверьте выбранные регистрации."}) from exc
            if PartnerProgram.objects.filter(pk=program_id, solution_storage_mode="solution").exists():
                program = managed_program(program_id, request.user)
                action_url = solution_management_url(program, "registration")
                return redirect(f"{action_url}?{urlencode([('registration', pk) for pk in ids])}")
            if request.method == "POST" and selection is None:
                try:
                    token = request.POST.get("preview_token", "")
                    if not token or len(token) > service.MAX_PREVIEW_TOKEN_LENGTH:
                        raise service.RemovalConflict()
                    result = service.apply_removal(program_id, request.user, ids, token)
                except service.RemovalConflict as exc:
                    error, status = _error_text(exc.detail), exc.status_code
                else:
                    self.message_user(
                        request, f"Удалено регистраций — {result['removed']}.", messages.SUCCESS
                    )
                    return redirect(list_url)
            preview = service.preview_removal(program_id, request.user, ids)
        except APIException as exc:
            error, status = _error_text(exc.detail), exc.status_code
        return render(
            request,
            "partner_programs/admin/participant_removal.html",
            {
                **self.admin_site.each_context(request),
                "title": "Удалить регистрации участников",
                "list_url": list_url,
                "preview": preview,
                "confirm_url": reverse(REMOVAL_URL, args=[program_id]),
                "error": error,
            },
            status=status,
        )
