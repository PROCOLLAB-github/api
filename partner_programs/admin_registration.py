"""Редактор анкеты с общей для Django-админки и API логикой сохранения."""

import json
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.db import transaction
from django.forms import BaseFormSet, formset_factory
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.utils.translation import override
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException

from partner_programs.registration_regions import REGIONS
from partner_programs.services import native_registration as registration


REGISTRATION_ADMIN_URL = "admin:partner_programs_partnerprogram_registration"
FIELD_LABELS = {
    "text": "Короткий текст",
    "textarea": "Развёрнутый ответ",
    "number": "Число",
    "date": "Дата",
    "select": "Один вариант из списка",
    "multiselect": "Несколько вариантов",
}
SOURCE_LABELS = {
    "own": "Свой список",
    "universities": "Справочник вузов",
    "regions": "Справочник регионов",
}
CHOICE_TYPES = ("select", "multiselect")


def error_text(detail):
    if isinstance(detail, dict):
        return " ".join(
            error_text(value)
            for key, value in detail.items()
            if key not in ("code", "section")
        )
    if isinstance(detail, (tuple, list)):
        return " ".join(error_text(value) for value in detail)
    return str(detail)


def option_lines(options):
    # Keep a multiline spreadsheet cell or a leading quote intact across edits.
    return "\n".join(
        json.dumps(option, ensure_ascii=False)
        if "\n" in option or "\r" in option or option.startswith('"')
        else option
        for option in options
    )


def options_from_lines(value):
    options = []
    for line in value.split("\n"):
        line = line.strip()
        if not line:
            continue
        if line.startswith('"'):
            try:
                line = json.loads(line)
            except json.JSONDecodeError:
                pass
        options.append(line)
    return options


class RegistrationForm(forms.Form):
    revision = forms.IntegerField(
        label="Версия анкеты", min_value=0, widget=forms.HiddenInput
    )
    mode = forms.ChoiceField(
        label="Способ регистрации",
        choices=(("native", "Через PROCOLLAB"), ("external", "Через внешний сайт")),
        widget=forms.RadioSelect,
    )
    confirm_archive = forms.BooleanField(
        label="Подтверждаю удаление полей из новой анкеты с сохранением прежних ответов",
        required=False,
    )


class RegistrationFieldForm(forms.Form):
    id = forms.RegexField(
        r"\Af[a-f0-9]{32}\Z",
        label="Идентификатор поля",
        required=False,
        widget=forms.HiddenInput,
    )
    label = forms.CharField(label="Название поля", max_length=255)
    type = forms.ChoiceField(
        label="Тип ответа",
        choices=[(kind, FIELD_LABELS[kind]) for kind in registration.FIELD_TYPES],
        initial="text",
    )
    help_text = forms.CharField(
        label="Подсказка участнику", required=False, max_length=1000
    )
    required = forms.BooleanField(label="Обязательное поле", required=False)
    source = forms.ChoiceField(
        label="Источник вариантов",
        choices=[(source, SOURCE_LABELS[source]) for source in registration.SOURCES],
        initial="own",
    )
    options = forms.CharField(
        label="Варианты ответа",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="По одному варианту на строке. Используется для своего списка.",
    )
    options_file = forms.FileField(
        label="Импортировать варианты из файла",
        required=False,
        help_text="XLSX или CSV в UTF-8, один столбец без заголовка, до 2 МБ.",
        widget=forms.FileInput(attrs={"accept": ".xlsx,.csv"}),
    )
    allow_other = forms.BooleanField(label="Разрешить вариант «Другое»", required=False)

    def clean(self):
        data = super().clean()
        data["id"] = data.get("id") or "f" + uuid4().hex
        choice = data.get("type") in CHOICE_TYPES
        own_list = choice and data.get("source") == "own"
        data["options"] = options_from_lines(data.get("options", "")) if own_list else []
        if not choice:
            data["source"] = "own"
            data["allow_other"] = False
        upload = data.get("options_file")
        if upload and not data.get("DELETE"):
            if not own_list:
                self.add_error(
                    "options_file", "Импорт доступен для поля со своим списком вариантов."
                )
            else:
                try:
                    self.import_result = registration.import_options(upload)
                except APIException as error:
                    self.add_error("options_file", error_text(error.detail))
                else:
                    data["options"] = self.import_result["options"]
        return data


class RegistrationFieldFormSet(BaseFormSet):
    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields["ORDER"].label = "Позиция в анкете"
        form.fields["ORDER"].widget.attrs["min"] = 1
        form.fields["DELETE"].label = "Убрать поле из новой анкеты"

    def schema(self, mode, *, publishing=False):
        return registration.clean_schema(
            {
                "mode": mode,
                "fields": [
                    {
                        key: form.cleaned_data[key]
                        for key in (
                            "id",
                            "label",
                            "type",
                            "help_text",
                            "required",
                            "source",
                            "options",
                            "allow_other",
                        )
                    }
                    for form in self.ordered_forms
                ],
            },
            publishing=publishing,
        )

    def retain_imports(self, request):
        for form in self.forms:
            result = getattr(form, "import_result", None)
            if result is None:
                continue
            # Browsers cannot restore an uploaded file to a file input.
            form.data[form.add_prefix("options")] = option_lines(result["options"])
            messages.info(
                request,
                f"Поле «{form.cleaned_data.get('label') or 'Без названия'}». "
                f"Импортировано вариантов: {len(result['options'])}. "
                f"Повторов: {result['duplicates']}. Пустых строк: {result['blanks']}.",
            )


FieldFormSet = formset_factory(
    RegistrationFieldForm,
    formset=RegistrationFieldFormSet,
    extra=0,
    can_order=True,
    can_delete=True,
    max_num=100,
    validate_max=True,
    absolute_max=200,
)


def preview_form(schema):
    form = forms.Form(prefix="preview")
    for field in schema["fields"]:
        common = {
            "label": field["label"],
            "help_text": field["help_text"],
            "required": field["required"],
        }
        kind = field["type"]
        if kind in CHOICE_TYPES and field["source"] == "universities":
            item = forms.CharField(
                widget=forms.TextInput(
                    attrs={"placeholder": "Поиск по справочнику вузов"}
                ),
                **common,
            )
        elif kind in CHOICE_TYPES:
            options = REGIONS if field["source"] == "regions" else field["options"]
            choices = [(value, value) for value in options]
            if kind != "multiselect":
                choices.insert(0, ("", "Выберите вариант"))
            if field["allow_other"]:
                choices.append(("__other__", "Другое"))
            field_class = (
                forms.MultipleChoiceField if kind == "multiselect" else forms.ChoiceField
            )
            item = field_class(choices=choices, **common)
        elif kind == "number":
            item = forms.FloatField(**common)
        elif kind == "date":
            item = forms.DateField(
                widget=forms.DateInput(attrs={"type": "date"}), **common
            )
        else:
            item = forms.CharField(
                widget=forms.Textarea(attrs={"rows": 3})
                if kind == "textarea"
                else forms.TextInput,
                **common,
            )
        form.fields[field["id"]] = item
    return form


def add_field(data):
    total_name = "fields-TOTAL_FORMS"
    try:
        count = int(data.get(total_name, ""))
    except ValueError:
        return "Обновите страницу. Не удалось прочитать количество полей."
    if count < 0 or count >= FieldFormSet.max_num:
        return f"В анкете может быть не более {FieldFormSet.max_num} полей."
    data[total_name] = str(count + 1)
    data[f"fields-{count}-type"] = "text"
    data[f"fields-{count}-source"] = "own"
    return None


class ProgramRegistrationAdminMixin:
    def get_urls(self):
        return [
            path(
                "<int:object_id>/registration/",
                self.admin_site.admin_view(self.registration_view),
                name="partner_programs_partnerprogram_registration",
            )
        ] + super().get_urls()

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def registration_view(self, request, object_id):
        with override("ru"):
            response = self._registration_view(request, object_id)
        # HTTPS form submissions without Origin must carry a same-origin Referer.
        response["Referrer-Policy"] = "same-origin"
        response["Cache-Control"] = "private, no-store"
        return response

    def _registration_view(self, request, object_id):
        program = self.get_object(request, str(object_id))
        if program is None or not self.has_change_permission(request, program):
            return HttpResponseForbidden(
                "Нет доступа к анкете этой программы.",
                content_type="text/plain; charset=utf-8",
            )
        state = registration.settings_data(program, answered=())
        post = request.POST.copy() if request.method == "POST" else None
        action = post.get("action") if post is not None else None
        add_error = add_field(post) if action == "add" else None
        form = RegistrationForm(
            post, initial={"revision": state["revision"], "mode": state["draft"]["mode"]}
        )
        fields = FieldFormSet(
            post,
            request.FILES if post is not None else None,
            initial=[
                {**field, "options": option_lines(field["options"])}
                for field in state["draft"]["fields"]
            ],
            prefix="fields",
        )
        preview_mode = state["draft"]["mode"]
        preview = None
        if post is None and request.GET.get("preview") == "1":
            preview = preview_form(state["draft"])
        status = 200
        if post is not None:
            form_valid = form.is_valid()
            fields_valid = fields.is_valid()
            fields.retain_imports(request)
            if add_error:
                form.add_error(None, add_error)
                status = 400
            elif action not in ("add", "import", "preview", "save", "save_and_materials", "publish"):
                form.add_error(None, "Выберите действие с анкетой.")
                status = 400
            elif not (form_valid and fields_valid):
                status = 400
            elif action in ("preview", "save", "save_and_materials", "publish"):
                try:
                    preview_mode = form.cleaned_data["mode"]
                    schema = fields.schema(preview_mode, publishing=action == "publish")
                    if action == "preview":
                        preview = preview_form(schema)
                    else:
                        self._save_registration(request, program, form, schema, action)
                        destination = (
                            "admin:program_materials" if action == "save_and_materials"
                            else REGISTRATION_ADMIN_URL
                        )
                        return redirect(destination, program.pk)
                except APIException as error:
                    status = error.status_code
                    if (
                        isinstance(error.detail, dict)
                        and "confirm_archive" in error.detail
                    ):
                        form.add_error(
                            "confirm_archive", error_text(error.detail["confirm_archive"])
                        )
                    else:
                        form.add_error(None, error_text(error.detail))
        request.current_app = self.admin_site.name
        return render(
            request,
            "partner_programs/admin/registration.html",
            {
                **self.admin_site.each_context(request),
                "title": f"Регистрация · {program.name}",
                "opts": self.model._meta,
                "program": program,
                "form": form,
                "fields": fields,
                "preview": preview,
                "preview_mode": preview_mode,
                "state": state,
                "registration_link": (state["link"] or "")
                if (state["link"] or "").lower().startswith(("https://", "http://"))
                else "",
                "conflict": status == 409,
                "editor_url": reverse(REGISTRATION_ADMIN_URL, args=[program.pk]),
                "change_url": reverse(
                    "admin:partner_programs_partnerprogram_change", args=[program.pk]
                ),
                "launch_url": reverse(
                    "admin:partner_programs_partnerprogram_launch", args=[program.pk]
                ),
                "external_settings_url": reverse(
                    "admin:partner_programs_partnerprogram_launch_settings",
                    args=[program.pk, "basic"],
                ),
            },
            status=status,
        )

    @transaction.atomic
    def _save_registration(self, request, program, form, schema, action):
        publish = action == "publish"
        registration.save_settings(
            program.pk,
            request.user,
            {
                "revision": form.cleaned_data["revision"],
                "draft": schema,
                "confirm_archive": form.cleaned_data["confirm_archive"],
            },
            publish=publish,
        )
        message = "Анкета опубликована." if publish else "Черновик анкеты сохранён."
        self.log_change(request, program, message)
        self.message_user(request, message, messages.SUCCESS)
