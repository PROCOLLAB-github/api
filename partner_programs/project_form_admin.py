"""Django admin editor for the shared program project form mutation."""

from django import forms
from django.contrib import messages
from django.shortcuts import redirect
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException

from partner_programs.admin_publication import ProgramCaseForm, _error_text
from partner_programs.models import PartnerProgramField
from partner_programs.project_form_policy import PROJECT_SECTIONS
from partner_programs.project_field_admin import ProjectFieldAdminForm
from partner_programs.project_team_policy import MAX_TEAM_SIZE
from partner_programs.services.program_launch import managed_program
from partner_programs.services.project_form import FORM_TYPES, project_form_data, save_project_form

ADMIN_PROJECT_FORM = "admin:partner_programs_partnerprogram_project_form"


SECTION_LABELS = {
    "partners": "Партнёры",
    "achievements": "Достижения",
    "vacancies": "Вакансии",
    "program_data": "Данные программы",
}


def visibility_choice(label):
    return forms.TypedChoiceField(
        label=label,
        choices=(("", "Без изменений"), ("show", "Показывать"), ("hide", "Скрыть")),
        coerce=lambda value: value == "show",
        required=False,
        empty_value=None,
    )


class ProjectFormSettings(ProgramCaseForm):
    expected_revision = forms.CharField(widget=forms.HiddenInput, max_length=64)
    team_min_size = forms.IntegerField(
        label="Минимум участников команды",
        min_value=1,
        max_value=MAX_TEAM_SIZE,
        required=False,
    )
    team_max_size = forms.IntegerField(
        label="Максимум участников команды",
        min_value=1,
        max_value=MAX_TEAM_SIZE,
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for key in PROJECT_SECTIONS:
            self.fields[key] = visibility_choice(SECTION_LABELS[key])


class ProjectFormField(ProjectFieldAdminForm):
    is_visible = visibility_choice("Видимость поля")
    id = forms.IntegerField(widget=forms.HiddenInput, min_value=1, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current_type = self.initial.get("field_type")
        choices = {current_type} if self.initial.get("standard") else {*FORM_TYPES, current_type}
        self.fields["field_type"].choices = [
            (key, label) for key, label in PartnerProgramField.FIELD_TYPES if key in choices
        ]
        self.fields["field_type"].initial = "text"


ProjectFormFields = forms.formset_factory(ProjectFormField, extra=1, can_delete=True)


@require_http_methods(["GET", "HEAD", "POST"])
def project_form_admin(request, object_id, *, model_admin):
    program = managed_program(object_id, request.user)
    snapshot = project_form_data(program)
    payload = request.POST if request.method == "POST" else None
    form = ProjectFormSettings(
        payload,
        initial={
            "expected_updated_at": snapshot["updated_at"].isoformat(),
            "expected_revision": snapshot["revision"],
            "options": "\n".join(case["name"] for case in snapshot["cases"]),
            "team_min_size": snapshot["team_min_size"],
            "team_max_size": snapshot["team_max_size"],
            **{key: "show" if visible else "hide" for key, visible in snapshot["sections"].items()},
        },
    )
    fields = ProjectFormFields(
        payload,
        initial=[
            {
                **row,
                "options": "\n".join(row["options"]),
                "is_visible": "show" if row["is_visible"] else "hide",
            }
            for row in snapshot["fields"]
        ],
    )
    status = 200
    if payload is not None:
        status = 400
        if form.is_valid() and fields.is_valid():
            data = form.cleaned_data
            data["cases"] = data.pop("options")
            sections = {key: data.pop(key) for key in PROJECT_SECTIONS}
            data["sections"] = {key: value for key, value in sections.items() if value is not None}
            data["fields"] = [
                {key: value for key, value in row.items() if key != "DELETE" and value is not None}
                for row in fields.cleaned_data
                if row and not row["DELETE"]
            ]
            try:
                save_project_form(program.pk, request.user, data)
            except APIException as error:
                form.add_error(None, _error_text(error.detail))
                status = error.status_code
            else:
                model_admin.log_change(request, program, "Изменена заявка проекта.")
                model_admin.message_user(
                    request, "Заявка проекта сохранена.", messages.SUCCESS
                )
                return redirect(ADMIN_PROJECT_FORM, program.pk)
    return model_admin._render_launch(
        request,
        "Заявка проекта",
        program=program,
        form=form,
        form_fields=fields,
        mode="project_form",
        status=status,
    )
