from collections.abc import Mapping
from urllib.parse import urlencode

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe
from rest_framework.exceptions import (
    PermissionDenied as APIPermissionDenied,
    ValidationError,
)

from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import managed_program
from partner_programs.services.management_criteria import criteria_data, save_criteria
from partner_programs.services.results import ResultsQuery, results_data
from partner_programs.services.results_excel import results_workbook_response
from project_rates.criteria_policy import CriteriaConflict


CRITERION_TYPES = {
    "int": "Баллы (целые числа)",
    "bool": "Да или нет",
    "str": "Текст",
    "float": "Баллы (дробные числа)",
}


class CriterionEditForm(forms.Form):
    name = forms.CharField(label="Название", max_length=50, strip=False)
    description = forms.CharField(
        label="Описание",
        required=False,
        strip=False,
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    type = forms.ChoiceField(label="Тип критерия")
    min_value = forms.CharField(
        label="Минимум",
        required=False,
        widget=forms.NumberInput(attrs={"step": "any"}),
    )
    max_value = forms.CharField(
        label="Максимум",
        required=False,
        widget=forms.NumberInput(attrs={"step": "any"}),
    )

    def __init__(self, snapshot, criterion=None, data=None):
        super().__init__(
            data=data,
            initial=criterion,
            auto_id=f"id_criterion_{criterion['id'] if criterion else 'new'}_%s",
        )
        types = list(snapshot["supported_types"])
        if criterion and criterion["type"] == "float":
            types.append("float")
        self.fields["type"].choices = [(kind, CRITERION_TYPES[kind]) for kind in types]
        for field in self.fields.values():
            field.error_messages["required"] = "Заполните это поле."
        self.fields["type"].error_messages["invalid_choice"] = "Выберите допустимый тип."
        self.fields["name"].error_messages[
            "max_length"
        ] = "Название должно содержать не больше 50 символов."
        self.fields["description"].error_messages[
            "max_length"
        ] = "Описание должно содержать не больше 4000 символов."

    def criterion_data(self, criterion):
        row = dict(self.cleaned_data)
        for bound in ("min_value", "max_value"):
            row[bound] = row[bound] or None
        if criterion:
            row["id"] = criterion["id"]
            if not row["description"] and criterion["description"] is None:
                row["description"] = None
        return row


def _admin_program(request, object_id, admin_site):
    if not admin_site.has_permission(request):
        raise PermissionDenied("У вас нет доступа к администрированию программы.")
    try:
        program_id = int(object_id)
    except (TypeError, ValueError) as error:
        raise Http404("Программа не найдена.") from error
    try:
        return managed_program(program_id, request.user)
    except APIPermissionDenied as error:
        raise PermissionDenied(str(error.detail)) from error


def _page_context(request, program, admin_site, title):
    return {
        **admin_site.each_context(request),
        "title": title,
        "program": program,
        "program_url": reverse(
            "admin:partner_programs_partnerprogram_change",
            args=[program.pk],
            current_app=admin_site.name,
        ),
    }


def _errors(detail):
    if isinstance(detail, Mapping):
        if "detail" in detail:
            return _errors(detail["detail"])
        return [message for item in detail.values() for message in _errors(item)]
    if isinstance(detail, (tuple, list)):
        return [message for item in detail for message in _errors(item)]
    return [str(detail)]


@require_http_methods(["GET", "HEAD", "POST"])
def program_criteria_page(request, object_id, *, admin_site=admin.site):
    program = _admin_program(request, object_id, admin_site)
    request.current_app = admin_site.name
    snapshot = criteria_data(program)
    edited_id = None
    bound_form = None
    errors = []
    status = 200
    if request.method == "POST":
        if snapshot["locked"]:
            errors = [
                "В программе уже сохранена первая оценка. Критерии больше нельзя менять."
            ]
            status = 409
        else:
            try:
                edited_id, bound_form = _save_criterion_from_admin(
                    request, program, snapshot
                )
                if bound_form is None:
                    messages.success(request, "Критерии программы сохранены.")
                    return redirect(
                        reverse(
                            "admin:program_evaluation_criteria",
                            args=[program.pk],
                            current_app=admin_site.name,
                        )
                    )
                status = 400
            except CriteriaConflict as error:
                errors = _errors(error.detail)
                status = 409
                program.refresh_from_db()
                snapshot = criteria_data(program)
            except ValidationError as error:
                errors = _errors(error.detail)
                status = 400
            except APIPermissionDenied as error:
                raise PermissionDenied(str(error.detail)) from error

    entries = [
        {
            "criterion": row,
            "type_label": CRITERION_TYPES.get(row["type"], row["type"]),
            "form": (
                None
                if snapshot["locked"]
                else (
                    bound_form
                    if edited_id == row["id"] and bound_form is not None
                    else CriterionEditForm(snapshot, row)
                )
            ),
        }
        for row in snapshot["criteria"]
    ]
    return render(
        request,
        "partner_programs/admin/program_evaluation_criteria.html",
        {
            **_page_context(request, program, admin_site, "Критерии оценивания"),
            "entries": entries,
            "locked": snapshot["locked"],
            "expected_updated_at": snapshot["updated_at"].isoformat(),
            "expected_revision": snapshot["revision"],
            "expected_version": program.evaluation_criteria_version,
            "add_form": (
                bound_form
                if edited_id is None and bound_form is not None
                else CriterionEditForm(snapshot)
            )
            if not snapshot["locked"]
            else None,
            "errors": list(dict.fromkeys(errors)),
        },
        status=status,
    )


def _save_criterion_from_admin(request, program, snapshot):
    try:
        raw_id = request.POST.get("criterion_id")
        edited_id = int(raw_id) if raw_id else None
        expected_version = int(request.POST.get("expected_version", ""))
    except ValueError as error:
        raise ValidationError("Обновите страницу с критериями.") from error
    rows = {row["id"]: row for row in snapshot["criteria"]}
    if edited_id is not None and edited_id not in rows:
        raise CriteriaConflict(
            "stale_criteria", "Набор критериев изменился. Обновите страницу."
        )
    action = request.POST.get("action")
    form = None
    if action == "delete" and edited_id is not None:
        del rows[edited_id]
    elif action == "save":
        criterion = rows.get(edited_id)
        form = CriterionEditForm(snapshot, criterion, data=request.POST)
        if not form.is_valid():
            return edited_id, form
        rows[edited_id] = form.criterion_data(criterion)
    else:
        raise ValidationError("Выберите сохранение или удаление критерия.")
    try:
        save_criteria(
            program.pk,
            request.user,
            {
                "expected_updated_at": request.POST.get("expected_updated_at"),
                "expected_revision": request.POST.get("expected_revision"),
                "criteria": list(rows.values()),
            },
            expected_version=expected_version,
        )
    except ValidationError as error:
        if form is None:
            raise
        form.add_error(None, _errors(error.detail))
        return edited_id, form
    return None, None


def _result_query(params):
    query = params.copy()
    case = query.get("case", "")
    if case.startswith("case:"):
        query["case_scope"] = "selected"
        query["case_name"] = case.removeprefix("case:")
    elif case == "without_case":
        query["case_scope"] = "without_case"
    elif case not in ("", "all"):
        raise ValidationError("Выберите существующий кейс.")
    serializer = ResultsQuery(data=query)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


@require_safe
def program_results_page(request, object_id, *, admin_site=admin.site):
    program = _admin_program(request, object_id, admin_site)
    request.current_app = admin_site.name
    context = _page_context(request, program, admin_site, "Результаты оценивания")
    try:
        query = {**_result_query(request.GET), "scope": "current"}
        results = results_data(program, query)
    except ValidationError as error:
        field = get_program_case_field(program)
        context.update(
            query=request.GET,
            case_options=field.get_options_list() if field else [],
            errors=_errors(error.detail),
        )
        status = 400
    else:
        export_url = reverse(
            "admin:program_evaluation_results_export",
            args=[program.pk],
            current_app=admin_site.name,
        )
        case_selection = query["case_scope"]
        if case_selection == "selected":
            case_selection = "case:" + query["case_name"]
        context.update(
            results=results,
            query=query,
            case_options=results["case_options"],
            case_selection=case_selection,
            export_current=f"{export_url}?{urlencode(query)}",
            export_all=f"{export_url}?scope=all&order={query['order']}",
        )
        for group in results["groups"]:
            for project in group["projects"]:
                project["display_averages"] = [
                    project["averages"].get(str(criterion["id"]))
                    for criterion in results["criteria"]
                    if criterion["type"] in ("int", "float")
                ]
                for expert in project["experts"]:
                    expert["display_values"] = [
                        (
                            criterion["name"],
                            _display_score(criterion["type"], score["value"]),
                        )
                        for criterion, score in zip(results["criteria"], expert["values"])
                    ]
        status = 200
    return render(
        request,
        "partner_programs/admin/program_evaluation_results.html",
        context,
        status=status,
    )


def _display_score(kind, value):
    if kind == "bool":
        return {"True": "Да", "False": "Нет"}.get(value, value)
    return value


@require_safe
def program_results_export(request, object_id, *, admin_site=admin.site):
    program = _admin_program(request, object_id, admin_site)
    try:
        return results_workbook_response(
            results_data(program, _result_query(request.GET))
        )
    except ValidationError as error:
        request.current_app = admin_site.name
        return render(
            request,
            "partner_programs/admin/program_evaluation_results.html",
            {
                **_page_context(request, program, admin_site, "Результаты оценивания"),
                "errors": _errors(error.detail),
            },
            status=400,
        )
