"""Organizer commands via the same protected Solution writers as the program API."""

from django import forms
from django.conf import settings
from django.contrib import messages
from django.utils import translation
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from partner_programs import solution_forms
from partner_programs.models import PartnerProgram, PartnerProgramUserProfile
from partner_programs.permissions import can_manage_program
from partner_programs.services import (
    solution_archive_actions,
    solution_case_actions,
    solution_member_actions,
    solution_registration_actions,
    solution_submission_actions,
)
from partner_programs.services.solution_analytics import SolutionAnalyticsContext
from partner_programs.services.solution_program_report import build_solution_program_report
from partner_programs.solution_analytics_api import ManagerExportQuery, filtered_solution_rows
from partner_programs.solution_errors import MAX_ID, SolutionError
from partner_programs.solution_expert_admin import EXPERT_ACTIONS, evaluation_command
from partner_programs.solution_form_api import FormWriteSerializer
from partner_programs.solution_models import ProgramSolution
from partner_programs.solution_schema import FIELD_TYPES, PURPOSES, VALIDATION_DEFAULTS
from partner_programs.services.results_excel import export_solution_results
from project_rates.solution_evaluation_api import ResultsQuery
from project_rates.solution_results import results_data


ACTIONS = {
    "submit": ("Принять решение на оценивание", solution_submission_actions),
    "archive": ("Снять заявки", solution_archive_actions),
    "case": ("Сменить кейс", solution_case_actions),
    "member": ("Исключить участника из команды", solution_member_actions),
    "registration": ("Удалить регистрации", solution_registration_actions),
}
COUNTERS = {
    "ready_count": "Готовы к сдаче",
    "already_submitted_count": "Уже сданы",
    "score_count": "Сохранённые оценки",
    "removed_assignments_count": "Будут сняты назначения",
    "remaining_member_count": "Останется участников",
    "revoked_invitation_count": "Будут отозваны приглашения",
    "deleted_count": "Будут удалены регистрации",
    "archived_count": "Будут сняты заявки",
    "removed_member_count": "Состав команды изменится",
}
TEMPLATE_CHOICES = (("case_championship", "Кейс-чемпионат"), ("hackathon", "Хакатон"))
TYPE_CHOICES = {
    "text": "Короткий текст", "textarea": "Длинный текст", "checkbox": "Чекбокс",
    "select": "Выпадающий список", "radio": "Один вариант", "file": "Файл",
    "url": "Ссылка", "number": "Число",
}
PURPOSE_CHOICES = {
    "case": "Кейс", "description": "Описание", "presentation": "Презентация",
    "repository": "Репозиторий", "demo": "Демонстрация", "video": "Видео",
    "run_instructions": "Инструкция по запуску", "other": "Другое",
}


class CommandForm(forms.Form):
    preview_token = forms.CharField(max_length=200000, required=False, widget=forms.HiddenInput)


class FormRevision(forms.Form):
    expected_revision = forms.CharField(widget=forms.HiddenInput)
    template = forms.ChoiceField(label="Шаблон", choices=TEMPLATE_CHOICES)


class EditorField(forms.Form):
    id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    type = forms.ChoiceField(
        label="Тип", choices=[(value, TYPE_CHOICES.get(value, value)) for value in FIELD_TYPES]
    )
    purpose = forms.ChoiceField(
        label="Назначение", choices=[(value, PURPOSE_CHOICES.get(value, value)) for value in PURPOSES]
    )
    label = forms.CharField(label="Название", max_length=256)
    help_text = forms.CharField(label="Подсказка", required=False, max_length=4000)
    required = forms.BooleanField(label="Обязательное поле", required=False)
    options = forms.CharField(
        label="Варианты ответа", required=False, widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Каждый вариант с новой строки.",
    )
    min_length = forms.IntegerField(label="Минимум символов", required=False, min_value=0)
    max_length = forms.IntegerField(label="Максимум символов", required=False, min_value=0)
    minimum = forms.FloatField(label="Минимальное число", required=False)
    maximum = forms.FloatField(label="Максимальное число", required=False)
    allowed_extensions = forms.CharField(label="Расширения файлов через пробел", required=False)
    max_file_size_bytes = forms.IntegerField(label="Максимальный размер файла в байтах", required=False, min_value=1)


FormFields = forms.formset_factory(EditorField, extra=2, can_delete=True)


def managed_program(request, program_id):
    if not settings.PROGRAM_SOLUTIONS_ENABLED or not 0 < program_id <= MAX_ID:
        raise Http404
    program = get_object_or_404(PartnerProgram, pk=program_id, solution_storage_mode="solution")
    if not can_manage_program(request.user, program):
        raise Http404
    return program


def admin_template(request, admin_site, program, **context):
    return TemplateResponse(
        request, "partner_programs/admin/solution_management.html",
        {**admin_site.each_context(request), "program": program, **context},
    )


def solution_management_url(program, action=""):
    return reverse("admin:program_solution_management_action", args=(program.pk, action)) if action else reverse(
        "admin:program_solution_management", args=(program.pk,)
    )


def select_form(program, action, request, form_data):
    form = CommandForm(request.POST if request.method == "POST" else None)
    if action == "registration":
        form.fields["registration_ids"] = forms.ModelMultipleChoiceField(
            label="Регистрации", queryset=PartnerProgramUserProfile.objects.filter(
                partner_program=program, user__isnull=False,
            ).select_related("user").order_by("user__last_name", "pk"),
        )
        form.fields["registration_ids"].initial = request.GET.getlist("registration")
        return form
    rows = program.solutions.order_by("name", "pk")
    if action == "submit":
        rows = rows.filter(status="draft")
    if action in ("case", "member"):
        form.fields["solution_id"] = forms.ModelChoiceField(label="Решение", queryset=rows)
        if action == "case":
            case = next((field for field in form_data["fields"] if field["purpose"] == "case"), None)
            form.fields["case_name"] = forms.ChoiceField(
                label="Новый кейс", choices=[(name, name) for name in (case["options"] if case else [])],
            )
        else:
            solution_id = request.POST.get("solution_id") or request.GET.get("solution")
            if not solution_id or not solution_id.isdecimal() or len(solution_id) > 16:
                members = []
            else:
                selected = rows.filter(pk=int(solution_id)).first()
                members = selected.members.select_related("user").all() if selected else []
            choices = [(member.user_id, member.user.get_full_name() or member.user.email) for member in members]
            form.fields["user_id"] = forms.TypedChoiceField(label="Участник", choices=choices, coerce=int)
            form.fields["solution_id"].initial = solution_id
    else:
        form.fields["ids"] = forms.ModelMultipleChoiceField(label="Решения", queryset=rows)
    return form


def edit_form(request, admin_site, program):
    data = solution_forms.management_data(program)
    initial = data["form"]
    field_initial = [
        {**field, **field["validation"], "options": "\n".join(field["options"]),
         "allowed_extensions": " ".join(field["validation"]["allowed_extensions"])}
        for field in initial["fields"]
    ]
    posted = request.POST if request.method == "POST" else None
    revision = FormRevision(posted, initial={
        "template": initial["template"], "expected_revision": initial["revision"],
    })
    fields = FormFields(posted, initial=field_initial)
    error = None
    if posted is not None and revision.is_valid() and fields.is_valid():
        values = []
        for field in fields.cleaned_data:
            if not field or field.get("DELETE"):
                continue
            values.append({
                "id": field["id"], "type": field["type"], "purpose": field["purpose"],
                "label": field["label"], "help_text": field["help_text"],
                "required": field["required"], "position": len(values),
                "options": [value.strip() for value in field["options"].splitlines() if value.strip()],
                "validation": {**{key: field[key] for key in VALIDATION_DEFAULTS},
                               "allowed_extensions": field["allowed_extensions"].lower().split()},
            })
        serializer = FormWriteSerializer(data={**revision.cleaned_data, "fields": values})
        if serializer.is_valid():
            try:
                solution_forms.save_form(program_id=program.pk, actor=request.user, **serializer.validated_data)
            except SolutionError as exc:
                error = exc.payload["detail"]
            else:
                messages.success(request, "Форма решения сохранена.")
                return redirect(solution_management_url(program, "form"))
        else:
            error = "Проверьте назначение, варианты и ограничения полей."
    return admin_template(
        request, admin_site, program, title="Форма решения", form=revision, fields=fields,
        error=error, management_url=solution_management_url(program),
    )


@never_cache
@translation.override("ru")
@require_http_methods(["GET", "POST"])
def solution_management_page(request, program_id, action=None, *, admin_site):
    program = managed_program(request, program_id)
    if action == "form":
        return edit_form(request, admin_site, program)
    if action in EXPERT_ACTIONS:
        return evaluation_command(
            request, admin_site, program, action, management_url=solution_management_url(program),
        )
    if action == "export":
        if request.method != "GET":
            raise Http404
        query = ManagerExportQuery(data=request.GET)
        if not query.is_valid():
            raise Http404
        filters = query.validated_data
        context = SolutionAnalyticsContext(program)
        selected = (
            {solution.pk for solution, _ in filtered_solution_rows(context, filters)}
            if filters["kind"] in ("solutions", "submitted") else None
        )
        response = HttpResponse(
            build_solution_program_report(context, filters["kind"], solution_ids=selected),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="program-{program.pk}-solutions.xlsx"'
        return response
    if action in ("results", "results-export"):
        if request.method != "GET":
            raise Http404
        query = ResultsQuery(data={})
        query.is_valid(raise_exception=True)
        results = results_data(program, {**query.validated_data, "scope": "all"})
        if action == "results-export":
            response = HttpResponse(
                export_solution_results(results),
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            response["Content-Disposition"] = f'attachment; filename="program-{program.pk}-solution-results.xlsx"'
            return response
        return admin_template(
            request, admin_site, program, title="Результаты решений", solution_results=results,
            management_url=solution_management_url(program),
            result_export_url=solution_management_url(program, "results-export"),
        )
    if action is None:
        if request.method != "GET":
            raise Http404
        search = request.GET.get("q", "")[:200].strip()
        solutions = ProgramSolution.all_objects.filter(program=program).select_related(
            "captain"
        ).prefetch_related("members").order_by("archived_at", "name", "pk")
        if search:
            solutions = solutions.filter(name__icontains=search)
        page = Paginator(solutions, 50).get_page(request.GET.get("page"))
        return admin_template(
            request, admin_site, program, title="Заявки на основе решений",
            solutions=page.object_list, page=page, search=search,
            action_links=[
                (name, solution_management_url(program, key)) for key, (name, _) in ACTIONS.items()
            ] + [
                ("Форма решения", solution_management_url(program, "form")),
                ("Результаты решений", solution_management_url(program, "results")),
            ] + (
                [
                    (label, solution_management_url(program, key))
                    for key, label in EXPERT_ACTIONS.items()
                    if key != "reminders" or program.is_distributed_evaluation
                ]
                if program.is_competitive else []
            ),
            members_url=solution_management_url(program, "member"),
            export_url=solution_management_url(program, "export"),
        )
    if action not in ACTIONS:
        raise Http404
    title, service = ACTIONS[action]
    form = select_form(program, action, request, solution_forms.management_data(program)["form"])
    preliminary = None
    error = None
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data.copy()
        solution = data.pop("solution_id", None)
        args = (program.pk, solution.pk, request.user) if solution else (program.pk, request.user)
        key = "registration_ids" if action == "registration" else "ids"
        if key in data:
            data[key] = sorted(data[key].values_list("pk", flat=True))
            if len(data[key]) > 10000:
                data = None
                error = "Выберите до 10 000 строк за одно действие."
        if data is not None:
            if action == "submit":
                data["action"] = "submit"
            try:
                if request.POST.get("stage") == "apply":
                    service.apply(*args, data)
                    messages.success(request, "Изменения сохранены.")
                    return redirect(solution_management_url(program))
                preliminary = service.preview(*args, data)
            except SolutionError as exc:
                error = exc.payload["detail"]
    preview_token = preliminary["preview_token"] if preliminary else None
    preview_counts = [
        (label, preliminary[key]) for key, label in COUNTERS.items()
        if preliminary and key in preliminary
    ]
    return admin_template(
        request, admin_site, program, title=title, form=form, error=error,
        preview=preliminary, preview_counts=preview_counts, preview_token=preview_token,
        choose_solution=action == "member", management_url=solution_management_url(program),
    )
