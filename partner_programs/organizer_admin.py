from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import path
from django.utils.decorators import method_decorator
from django.utils.translation import override
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import (
    APIException,
    PermissionDenied as ApiPermissionDenied,
)

from partner_programs.services import organizers
from partner_programs.services.evaluation_access import is_evaluation_manager


ORGANIZERS_ADMIN_URL = "admin:program_organizers"


class OrganizerActionForm(forms.Form):
    action = forms.ChoiceField(
        choices=[(value, value) for value in ("invite", "resend", "revoke", "remove")],
        widget=forms.HiddenInput,
    )
    revision = forms.RegexField(r"\A[0-9a-f]{64}\Z", widget=forms.HiddenInput)
    email = forms.EmailField(label="Электронная почта", max_length=254, required=False)
    target_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput, required=False)

    def clean(self):
        data = super().clean()
        if data.get("action") == "invite":
            if not data.get("email"):
                self.add_error("email", "Укажите электронную почту.")
        elif not data.get("target_id"):
            self.add_error("target_id", "Выберите организатора или приглашение.")
        return data


class ProgramOrganizersAdminMixin:
    def get_urls(self):
        return [
            path(
                "<int:program_id>/organizers/",
                self.admin_site.admin_view(self.organizers_page),
                name="program_organizers",
            )
        ] + super().get_urls()

    def can_manage_organizers(self, request, program):
        return self.has_change_permission(request, program) and is_evaluation_manager(
            request.user, program
        )

    @method_decorator(never_cache)
    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def organizers_page(self, request, program_id):
        with override("ru"), transaction.atomic():
            try:
                return self._organizers_page(request, program_id)
            except ApiPermissionDenied as error:
                raise PermissionDenied(
                    "Нет доступа к организаторам этой программы."
                ) from error

    def _organizers_page(self, request, program_id):
        program = self.get_object(request, str(program_id))
        if program is None or not self.can_manage_organizers(request, program):
            raise PermissionDenied("Нет доступа к организаторам этой программы.")
        program = organizers.managed_program(program_id, request.user, lock=True)
        error = None
        status = 200
        form = OrganizerActionForm(request.POST if request.method == "POST" else None)
        if request.method == "POST":
            if form.is_valid():
                data = form.cleaned_data
                action = data["action"]
                revision = data["revision"]
                try:
                    if action == "invite":
                        organizers.invite(
                            program.pk, request.user, data["email"], revision
                        )
                    else:
                        execute = {
                            "resend": organizers.resend,
                            "revoke": organizers.revoke,
                            "remove": organizers.remove,
                        }[action]
                        result = execute(
                            program.pk, request.user, data["target_id"], revision
                        )
                        if result.get("access_removed"):
                            message = "Ваш доступ организатора снят."
                            self.log_change(request, program, message)
                            messages.success(request, message)
                            return redirect(
                                "admin:partner_programs_partnerprogram_changelist"
                            )
                except APIException as exc:
                    status = exc.status_code
                    error = (
                        exc.detail.get("detail", "")
                        if isinstance(exc.detail, dict)
                        else exc.detail
                    )
                    error = error or "Проверьте данные и повторите действие."
                else:
                    message = {
                        "invite": "Приглашение поставлено в очередь отправки.",
                        "resend": "Приглашение повторно поставлено в очередь отправки.",
                        "revoke": "Приглашение отозвано.",
                        "remove": "Доступ организатора снят.",
                    }[action]
                    self.log_change(request, program, message)
                    messages.success(request, message)
                    return redirect(ORGANIZERS_ADMIN_URL, program.pk)
            else:
                status = 400
                error = "Проверьте данные и повторите действие."
        snapshot = organizers.organizer_data(program, request.user)
        search = request.GET.get("q", "").strip()[:254]
        selected_status = request.GET.get("status", "")
        if selected_status not in {"joined", "pending", "expired"}:
            selected_status = ""
        needle = search.casefold()
        rows = [
            row
            for row in snapshot["organizers"]
            if (not selected_status or row["status"] == selected_status)
            and needle in f"{row.get('name') or ''} {row['email']}".casefold()
        ]
        response = render(
            request,
            "partner_programs/admin/program_organizers.html",
            {
                **self.admin_site.each_context(request),
                "title": "Организаторы программы",
                "program": program,
                "snapshot": snapshot,
                "rows": rows,
                "search": search,
                "selected_status": selected_status,
                "email": form["email"],
                "action_error": error,
            },
            status=status,
        )
        # Django checks the Referer on HTTPS form submissions without Origin.
        response["Referrer-Policy"] = "same-origin"
        return response
