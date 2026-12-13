"""Настройки запуска программы в Django-админке."""

from functools import wraps
from uuid import uuid4

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    Http404,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotFound,
)
from django.shortcuts import redirect, render
from django.urls import path
from django.utils import translation
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from rest_framework.exceptions import APIException

from partner_programs.constants import PROGRAM_CASE_FIELD_NAME
from partner_programs.forms import ProgramFieldInlineFormSet
from partner_programs.models import PartnerProgram, PartnerProgramField
from partner_programs.services import program_launch as service
from partner_programs.services.project_field_definitions import validate_project_field_deletion


URL_PREFIX = "admin:partner_programs_partnerprogram_"
SECTION_TITLES = {
    "basic": "Основные настройки программы",
    "dates": "Сроки программы",
    "cases": "Кейсы программы",
}


def _error_text(detail):
    if isinstance(detail, dict):
        if "detail" in detail:
            return _error_text(detail["detail"])
        detail = detail.values()
    elif not isinstance(detail, (tuple, list)):
        return str(detail)
    return " ".join(_error_text(item) for item in detail)


def _russian_admin(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        with translation.override("ru"):
            try:
                return view(request, *args, **kwargs)
            except PermissionDenied as error:
                return HttpResponseForbidden(
                    str(error), content_type="text/plain; charset=utf-8"
                )
            except Http404:
                return HttpResponseNotFound(
                    "Программа не найдена.", content_type="text/plain; charset=utf-8"
                )
            except APIException as error:
                return render(
                    request,
                    "partner_programs/admin/program_launch.html",
                    {
                        "title": "Настройки программы",
                        "action_error": _error_text(error.detail),
                    },
                    status=error.status_code,
                )

    return wrapped


class ProgramCreateForm(forms.Form):
    name = forms.CharField(label="Название", max_length=255)
    format = forms.ChoiceField(label="Формат", choices=PartnerProgram.PROGRAM_FORMATS)
    idempotency_key = forms.UUIDField(
        label="Ключ создания программы", widget=forms.HiddenInput
    )


class ProgramSettingsForm(forms.Form):
    expected_updated_at = forms.DateTimeField(
        label="Версия программы", widget=forms.HiddenInput
    )

    def __init__(self, *args, program, section, **kwargs):
        super().__init__(*args, **kwargs)
        date_section = section == "dates"
        field_names = service.DATE_FIELDS if date_section else service.BASIC_FIELDS
        for name in field_names:
            model_field = program._meta.get_field(name)
            field = model_field.formfield(required=name == "name")
            if isinstance(field, forms.URLField):
                field = forms.CharField(
                    label=field.label,
                    help_text=field.help_text,
                    required=False,
                    widget=forms.URLInput,
                )
            if date_section:
                field.help_text = "Укажите московское время в формате ГГГГ-ММ-ДД ЧЧ:ММ."
                field.widget.format = "%Y-%m-%d %H:%M:%S.%f"
            self.fields[name] = field
            self.initial[name] = getattr(program, name)
        if date_section:
            self.fields["confirm_reopen"] = forms.BooleanField(
                label="Подтверждаю повторное открытие ранее закрытых сроков",
                required=False,
            )

    def settings_data(self):
        return {
            key: value
            for key, value in self.cleaned_data.items()
            if key == "expected_updated_at" or key in self.changed_data
        }


class ProgramCaseForm(forms.Form):
    options = forms.CharField(
        label="Названия кейсов",
        help_text="Каждый кейс с новой строки. Кейс с сохранёнными ответами нельзя удалить или переименовать.",
        widget=forms.Textarea(attrs={"rows": 8}),
        required=False,
    )
    expected_updated_at = forms.DateTimeField(
        label="Версия программы", widget=forms.HiddenInput
    )

    def clean_options(self):
        return [
            line.strip()
            for line in self.cleaned_data["options"].splitlines()
            if line.strip()
        ]


class ProgramPublishForm(forms.Form):
    revision = forms.RegexField(
        r"^[a-f0-9]{64}$", label="Версия проверки", widget=forms.HiddenInput
    )


class ReturnToDraftForm(forms.Form):
    expected_updated_at = forms.DateTimeField(
        label="Версия программы", widget=forms.HiddenInput
    )


class NonCaseFieldAdminForm(forms.ModelForm):
    class Meta:
        model = PartnerProgramField
        fields = "__all__"

    def clean(self):
        data = super().clean()
        if data.get("name") == PROGRAM_CASE_FIELD_NAME:
            self.add_error(
                "name", "Изменяйте системное поле в разделе «Кейсы программы»."
            )
        return data


class NonCaseFieldInlineFormSet(ProgramFieldInlineFormSet):
    def clean(self):
        super().clean()
        for form in self.deleted_forms:
            validate_project_field_deletion(form.instance)
        for form in self.forms:
            field = form.cleaned_data.get("id")
            if field and field.name == PROGRAM_CASE_FIELD_NAME:
                raise forms.ValidationError(
                    "Изменяйте системное поле в разделе «Кейсы программы»."
                )


class ProgramPublicationAdminMixin:
    @admin.display(description="Статус программы")
    def publication_status(self, program):
        return "Черновик" if program.draft else "Опубликована"

    def get_readonly_fields(self, request, obj=None):
        return (
            *super().get_readonly_fields(request, obj),
            "draft",
            "publication_status",
            "program_format",
            *service.BASIC_FIELDS,
            *service.DATE_FIELDS,
        )

    @transaction.atomic
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST":
            if object_id is None or "_saveasnew" in request.POST:
                return HttpResponseBadRequest(
                    "Создайте программу через форму добавления."
                )
            if str(unquote(object_id)).isdecimal():
                # Fetch the instance for ModelForm only after locking the settings row.
                program = self.model.objects.select_for_update().filter(
                    pk=unquote(object_id)
                ).first()
                if program is not None:
                    list(program.fields.select_for_update().order_by("pk"))
        return super().changeform_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        if not change:
            raise PermissionDenied("Создайте программу через форму добавления.")
        changed = set(form.changed_data) - set(self.get_readonly_fields(request, obj))
        fields = [
            field.name for field in obj._meta.concrete_fields if field.name in changed
        ]
        obj.save(update_fields=[*fields, "datetime_updated"])

    def get_urls(self):
        custom = [
            path(
                route,
                self.admin_site.admin_view(_russian_admin(view)),
                name=f"partner_programs_partnerprogram_{name}",
            )
            for route, name, view in (
                ("<int:object_id>/launch/", "launch", self.launch_view),
                (
                    "<int:object_id>/launch/settings/<str:section>/",
                    "launch_settings",
                    self.settings_view,
                ),
                ("<int:object_id>/launch/project-form/", "project_form", self.project_form_view),
                ("<int:object_id>/launch/preview/", "launch_preview", self.preview_view),
                ("<int:object_id>/launch/publish/", "publish", self.publish_view),
                (
                    "<int:object_id>/launch/unpublish/",
                    "unpublish",
                    self.return_to_draft_view,
                ),
            )
        ]
        return custom + super().get_urls()

    @method_decorator(_russian_admin)
    @method_decorator(require_http_methods(["GET", "POST"]))
    def add_view(self, request, form_url="", extra_context=None):
        if not service.can_create(request.user):
            raise PermissionDenied("У вас нет права создавать программы.")
        form = ProgramCreateForm(
            request.POST if request.method == "POST" else None,
            initial={"idempotency_key": uuid4()},
        )
        status = 200
        if request.method == "POST" and form.is_valid():
            try:
                program, created = service.create_program(request.user, form.cleaned_data)
            except APIException as error:
                form.add_error(None, _error_text(error.detail))
                status = error.status_code
            else:
                if created:
                    self.log_addition(request, program, "Создан черновик программы.")
                    self.message_user(
                        request, "Черновик программы создан.", messages.SUCCESS
                    )
                action = (
                    "change"
                    if self.has_view_or_change_permission(request, program)
                    else "launch"
                )
                return redirect(URL_PREFIX + action, program.pk)
        return self._render_launch(
            request, "Создание программы", form=form, mode="create", status=status
        )

    def _render_launch(self, request, title, *, program=None, status=200, **details):
        context = {
            **self.admin_site.each_context(request),
            "title": title,
            "opts": self.model._meta,
            "program": program,
            "can_view_program": bool(
                program and self.has_view_or_change_permission(request, program)
            ),
            **details,
        }
        request.current_app = self.admin_site.name
        response = render(
            request, "partner_programs/admin/program_launch.html", context, status=status
        )
        response["Cache-Control"] = "private, no-store"
        return response

    @method_decorator(require_safe)
    def launch_view(self, request, object_id):
        program = service.managed_program(object_id, request.user)
        return self._render_launch(
            request,
            "Подготовка к публикации",
            program=program,
            state=service.readiness(object_id, request.user),
            mode="launch",
        )

    @method_decorator(require_http_methods(["GET", "POST"]))
    def settings_view(self, request, object_id, section):
        if section not in SECTION_TITLES:
            raise Http404
        program = service.managed_program(object_id, request.user)
        data = request.POST if request.method == "POST" else None
        if section == "cases":
            state = service.case_settings(object_id, request.user)
            form = ProgramCaseForm(
                data,
                initial={
                    "expected_updated_at": state["updated_at"].isoformat(),
                    "options": "\n".join(state["options"]),
                },
            )
        else:
            form = ProgramSettingsForm(
                data,
                initial={"expected_updated_at": program.datetime_updated.isoformat()},
                program=program,
                section=section,
            )
        status = 200
        if request.method == "POST" and form.is_valid():
            try:
                if section == "cases":
                    service.save_cases(object_id, request.user, form.cleaned_data)
                else:
                    values = form.settings_data()
                    if set(values) - {"expected_updated_at", "confirm_reopen"}:
                        service.save_settings(object_id, request.user, section, values)
            except APIException as error:
                detail = error.detail
                if isinstance(detail, dict) and set(detail) <= set(form.fields):
                    for field, errors in detail.items():
                        form.add_error(field, _error_text(errors))
                else:
                    form.add_error(None, _error_text(detail))
                status = error.status_code
            else:
                self.log_change(request, program, SECTION_TITLES[section])
                self.message_user(
                    request, "Настройки программы сохранены.", messages.SUCCESS
                )
                if section == "cases" and request.POST.get("next") == "materials":
                    return redirect("admin:program_materials", object_id)
                return redirect(URL_PREFIX + "launch", object_id)
        return self._render_launch(
            request,
            SECTION_TITLES[section],
            program=program,
            form=form,
            mode="settings",
            section=section,
            status=status,
        )

    def project_form_view(self, request, object_id):
        from partner_programs.project_form_admin import project_form_admin

        return project_form_admin(request, object_id, model_admin=self)

    @method_decorator(require_safe)
    def preview_view(self, request, object_id):
        program = service.managed_program(object_id, request.user)
        preview = service.preview_program(object_id, request.user, request)
        images = {
            key: value
            for key in ("cover_image_address", "image_address")
            if (value := preview.get(key))
            and value.lower().startswith(("https://", "http://"))
        }
        return self._render_launch(
            request,
            "Предпросмотр для участника",
            program=program,
            preview=preview,
            images=images,
            mode="preview",
        )

    @method_decorator(require_POST)
    def publish_view(self, request, object_id):
        program = service.managed_program(object_id, request.user)
        form = ProgramPublishForm(request.POST)
        status = 400
        error_text = "Обновите страницу и повторите проверку публикации."
        if form.is_valid():
            try:
                service.publish_program(
                    object_id, request.user, form.cleaned_data["revision"]
                )
            except APIException as error:
                status, error_text = error.status_code, _error_text(error.detail)
            else:
                if program.draft:
                    self.log_change(request, program, "Программа опубликована.")
                    self.message_user(
                        request, "Программа опубликована.", messages.SUCCESS
                    )
                return redirect(URL_PREFIX + "launch", object_id)
        return self._render_launch(
            request,
            "Подготовка к публикации",
            program=program,
            mode="launch",
            state=service.readiness(object_id, request.user),
            action_error=error_text,
            status=status,
        )

    @method_decorator(require_http_methods(["GET", "POST"]))
    def return_to_draft_view(self, request, object_id):
        program = service.managed_program(object_id, request.user)
        form = ReturnToDraftForm(
            request.POST if request.method == "POST" else None,
            initial={"expected_updated_at": program.datetime_updated.isoformat()},
        )
        status = 200
        if request.method == "POST":
            status = 400
            if form.is_valid():
                try:
                    service.return_to_draft(
                        object_id, request.user, form.cleaned_data["expected_updated_at"]
                    )
                except APIException as error:
                    status = error.status_code
                    form.add_error(None, _error_text(error.detail))
                else:
                    if not program.draft:
                        self.log_change(
                            request, program, "Программа возвращена в черновик."
                        )
                        self.message_user(
                            request, "Программа возвращена в черновик.", messages.SUCCESS
                        )
                    return redirect(URL_PREFIX + "launch", object_id)
        return self._render_launch(
            request,
            "Возврат программы в черновик",
            program=program,
            form=form,
            mode="unpublish",
            status=status,
        )
