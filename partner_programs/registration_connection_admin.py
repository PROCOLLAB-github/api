from django import forms
from django.contrib import admin, messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.utils.html import format_html
from django.utils.translation import override
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException

from partner_programs.models import RegistrationConnectionRequest
from partner_programs.services.external_registration import (
    approve_connection,
    can_approve,
    request_connection,
)
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP


CONNECTION_ADMIN_URL = "admin:partner_programs_partnerprogram_registration_connection"


class RequestForm(forms.Form):
    url = forms.CharField(label="Сайт мероприятия", max_length=200, widget=forms.URLInput)
    comment = forms.CharField(
        label="Комментарий",
        max_length=2000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    contact = forms.CharField(label="Контакт для связи", max_length=500, required=False)


class ApprovalForm(forms.Form):
    request_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    url = forms.CharField(
        label="Ссылка на подключённую форму", max_length=200, widget=forms.URLInput
    )


class RegistrationConnectionAdminMixin:
    def get_urls(self):
        return [
            path(
                "<int:object_id>/registration/connection/",
                self.admin_site.admin_view(self.registration_connection_view),
                name="partner_programs_partnerprogram_registration_connection",
            ),
        ] + super().get_urls()

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def registration_connection_view(self, request, object_id):
        with override("ru"):
            response = self._registration_connection_view(request, object_id)
        response["Referrer-Policy"] = "same-origin"
        return response

    def _registration_connection_view(self, request, object_id):
        program = self.get_object(request, str(object_id))
        if program is None or not self.has_change_permission(request, program):
            return HttpResponseForbidden(
                "У вас нет доступа к регистрации этой программы."
            )
        request_row = program.registration_connection_requests.exclude(
            status=RegistrationConnectionRequest.Status.SUPERSEDED
        ).first()
        pending = (
            request_row
            and request_row.status == RegistrationConnectionRequest.Status.REQUESTED
        )
        post = request.POST if request.method == "POST" else None
        action = post.get("action") if post is not None else None
        allow_approval = can_approve(request.user)
        request_form = RequestForm(
            post if action == "request" else None,
            initial=(
                {
                    "url": request_row.website_url,
                    "comment": request_row.comment,
                    "contact": request_row.contact,
                }
                if request_row
                else {}
            ),
        )
        approval_form = ApprovalForm(
            post if action == "approve" else None,
            initial={"request_id": request_row.pk} if pending else {},
        )
        status = 200
        if post is not None:
            if action == "approve" and not allow_approval:
                return HttpResponseForbidden("У вас нет права подключать внешние формы.")
            if action not in ("request", "approve"):
                return HttpResponseForbidden("Действие с запросом недоступно.")
            form = approval_form if action == "approve" else request_form
            if form.is_valid():
                handler = (
                    approve_connection if action == "approve" else request_connection
                )
                try:
                    handler(program.pk, request.user, **form.cleaned_data)
                except APIException as error:
                    status = error.status_code
                    detail = error.detail
                    if isinstance(detail, dict) and "url" in detail:
                        form.add_error("url", detail["url"])
                    else:
                        form.add_error(
                            None,
                            detail.get("detail", str(detail))
                            if isinstance(detail, dict)
                            else detail,
                        )
                else:
                    messages.success(
                        request,
                        "Внешняя форма подключена."
                        if action == "approve"
                        else "Запрос отправлен.",
                    )
                    return redirect(CONNECTION_ADMIN_URL, program.pk)
            else:
                status = 400

        request.current_app = self.admin_site.name
        return render(
            request,
            "partner_programs/admin/registration_connection.html",
            {
                **self.admin_site.each_context(request),
                "title": "Подключение внешней формы",
                "opts": self.model._meta,
                "program": program,
                "connection": request_row,
                "request_form": request_form,
                "approval_form": approval_form
                if allow_approval and (pending or action == "approve")
                else None,
                "editor_url": reverse(
                    "admin:partner_programs_partnerprogram_registration",
                    args=[program.pk],
                ),
            },
            status=status,
        )


@admin.register(RegistrationConnectionRequest)
class RegistrationConnectionQueue(admin.ModelAdmin):
    list_display = ("program_link", "status", "created_at", "reviewed_at")
    list_display_links = None
    list_filter = ("status",)
    search_fields = ("program__name",)
    show_full_result_count = False

    def get_queryset(self, request):
        rows = super().get_queryset(request).select_related("program")
        if (
            not request.user.is_superuser
            and request.user.groups.filter(name=SCOPED_ADMIN_GROUP).exists()
        ):
            return rows.filter(program__managers=request.user)
        return rows

    def has_view_permission(self, request, obj=None):
        return (
            obj is None
            and can_approve(request.user)
            and request.user.has_perm("partner_programs.change_partnerprogram")
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Программа", ordering="program__name")
    def program_link(self, obj):
        return format_html(
            '<a href="{}">{}</a>',
            reverse(CONNECTION_ADMIN_URL, args=[obj.program_id]),
            obj.program.name,
        )
