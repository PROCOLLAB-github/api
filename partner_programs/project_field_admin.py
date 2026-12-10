from django import forms
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import ValidationError

from partner_programs.admin_publication import _error_text, _russian_admin
from partner_programs.models import PartnerProgramField
from partner_programs.services import management_project_fields as service
from partner_programs.services.program_launch import managed_program


ADMIN_PROJECT_FIELDS = "admin:program_project_fields"
ADMIN_PROJECT_FIELD = "admin:program_project_field"


class ProjectFieldAdminForm(forms.Form):
    label = forms.CharField(label="Название поля", max_length=256)
    field_type = forms.ChoiceField(label="Тип поля", choices=PartnerProgramField.FIELD_TYPES)
    is_required = forms.BooleanField(
        label="Обязательное поле", required=False, initial=service.REQUIRED_BY_DEFAULT
    )
    help_text = forms.CharField(
        label="Подсказка для команды", max_length=4000, required=False, widget=forms.Textarea
    )
    options = forms.CharField(
        label="Варианты ответа",
        required=False,
        help_text="Для выпадающего списка. По одному варианту на строку.",
        widget=forms.Textarea(attrs={"rows": 4}),
    )

    def __init__(self, *args, current_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["field_type"].choices = [
            (key, label)
            for key, label in PartnerProgramField.FIELD_TYPES
            if key in service.EDITABLE_TYPES or key == current_type
        ]

    def clean_options(self):
        return [line.strip() for line in self.cleaned_data["options"].splitlines() if line.strip()]


def _initial(field):
    if field is None:
        return {}
    return {
        "label": field.label,
        "field_type": field.field_type,
        "is_required": field.is_required,
        "help_text": field.help_text,
        "options": "\n".join(field.get_options_list()),
    }


@_russian_admin
@require_http_methods(["GET", "HEAD", "POST"])
def program_project_fields_page(request, object_id, field_id=None, *, admin_site):
    program = managed_program(object_id, request.user)
    field = service.get_project_field(program, field_id) if field_id is not None else None
    editing = request.POST.get("action") != "delete"
    data = request.POST if request.method == "POST" and editing else None
    form = ProjectFieldAdminForm(
        data, initial=_initial(field), current_type=field.field_type if field is not None else None
    )
    error = ""
    if request.method == "POST":
        try:
            if not editing and field is not None:
                service.delete_project_field(program.pk, request.user, field.pk)
                messages.success(request, "Поле проекта удалено.")
                return redirect(ADMIN_PROJECT_FIELDS, program.pk)
            if editing and form.is_valid():
                service.save_project_field(program.pk, request.user, form.cleaned_data, field_id)
                messages.success(request, "Поле проекта сохранено.")
                return redirect(ADMIN_PROJECT_FIELDS, program.pk)
        except ValidationError as exc:
            error = _error_text(exc.detail)

    fields = service.project_fields_data(program)["fields"]
    selected = next((row for row in fields if row["id"] == field_id), None)
    return render(
        request,
        "partner_programs/admin/project_fields.html",
        {
            **admin_site.each_context(request),
            "title": "Дополнительные поля проектов",
            "program": program,
            "fields": fields,
            "selected": selected,
            "form": form,
            "legacy_type": field is not None and field.field_type not in service.EDITABLE_TYPES,
            "error": error,
        },
        status=400 if error or form.errors else 200,
    )
