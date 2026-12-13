from urllib.parse import urlencode, urlsplit

from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from partner_programs.models import PartnerProgram
from partner_programs.program_projects_bulk_admin import program_projects_bulk_action
from partner_programs.serializers.project_case_drilldown import (
    EVALUATION_FILTER_CHOICES,
    INVALID_EVALUATION_FILTER,
    ProjectCaseListQuerySerializer,
    ProjectCaseRowSerializer,
)
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import is_evaluation_manager
from partner_programs.services.exports import case_projects_download
from partner_programs.project_case_admin import ADMIN_CASE_CHANGE
from partner_programs.project_detach_admin import ADMIN_PROJECT_DETACH
from partner_programs.project_manual_submission_admin import ADMIN_MANUAL_SUBMISSION
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.services.project_case_drilldown import case_project_rows
from partner_programs.services.project_evaluation_detail import project_evaluation_detail
from partner_programs.services.project_fields import program_link_fields
from partner_programs.services.project_team_snapshot import project_team_snapshot


PAGE_SIZE = 25
WITHOUT_CASE = "without_case"
NAMED_CASE_PREFIX = "case:"


def can_administer_program_projects(user):
    return user.is_active and user.is_staff and (
        user.has_perm("partner_programs.view_partnerprogramproject")
        or user.has_perm("partner_programs.change_partnerprogramproject")
    )


def program_projects_for_admin(user):
    programs = PartnerProgram.objects.all()
    if not can_administer_program_projects(user):
        return programs.none()
    if user.groups.filter(name=SCOPED_ADMIN_GROUP).exists():
        return programs.filter(Q(managers=user) | Q(experts__user=user)).distinct()
    return programs


class ProgramProjectFilters(forms.Form):
    search = forms.CharField(label="Название проекта", required=False)
    case = forms.ChoiceField(label="Кейс", required=False)
    submission = forms.ChoiceField(
        label="Сдача проекта", required=False,
        choices=[("all", "Все статусы"), ("submitted", "Сдано"), ("not_submitted", "Не сдано")],
    )
    evaluation = forms.ChoiceField(
        label="Оценивание",
        required=False,
        choices=EVALUATION_FILTER_CHOICES,
        error_messages={"invalid_choice": INVALID_EVALUATION_FILTER},
    )

    def __init__(self, data, *, case_options, submission_applicable):
        super().__init__(data)
        self.query_context = {"case_options": case_options, "submission_applicable": submission_applicable}
        cases = [("", "Все кейсы")]
        if case_options:
            cases.append((WITHOUT_CASE, "Без выбранного кейса"))
            cases.extend((f"{NAMED_CASE_PREFIX}{name}", name) for name in case_options)
        self.fields["case"].choices = cases
        if not submission_applicable:
            self.fields["submission"].choices = [("all", "Все статусы")]
            self.fields["evaluation"].choices = EVALUATION_FILTER_CHOICES[:1]

    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist"):
            for name in self.fields:
                if len(self.data.getlist(name)) > 1:
                    self.add_error(name, "Укажите параметр только один раз.")
        return data

    def selection(self):
        selected_case = self.cleaned_data["case"]
        filters = {
            "view": "case_analytics",
            "case_scope": "without_case" if selected_case == WITHOUT_CASE else "all",
            "search": self.cleaned_data["search"],
            "submission": self.cleaned_data["submission"] or "all",
            "evaluation": self.cleaned_data["evaluation"] or "all",
        }
        if selected_case.startswith(NAMED_CASE_PREFIX):
            filters.update(case_scope="selected", case_name=selected_case[len(NAMED_CASE_PREFIX):])
        query = ProjectCaseListQuerySerializer(data=filters, context=self.query_context)
        if query.is_valid():
            return query.validated_data
        self.add_error(None, "Проверьте выбранные фильтры.")
        return None


def _program_for_project_report(user, program_id):
    if not can_administer_program_projects(user):
        raise PermissionDenied("У вас нет доступа к проектам этой программы.")
    return get_object_or_404(program_projects_for_admin(user), pk=program_id)


def _safe_presentation_href(value):
    try:
        url = urlsplit(value or "")
    except ValueError:
        return ""
    return value if url.scheme in {"http", "https"} and url.netloc else ""


def _project_filters(params, program, field):
    return ProgramProjectFilters(
        params,
        case_options=field.get_options_list() if field else [],
        submission_applicable=program.is_competitive,
    )


@require_http_methods(["GET", "HEAD", "POST"])
def program_projects_page(request, object_id):
    program = _program_for_project_report(request.user, object_id)
    can_export = is_evaluation_manager(request.user, program)
    if "evaluation" in request.GET and not can_export:
        raise PermissionDenied("У вас нет доступа к фильтру оценивания этой программы.")
    field = get_program_case_field(program)
    form = _project_filters(request.GET, program, field)
    page = None
    results = []
    paging_query = ""
    selection = form.selection() if form.is_valid() else None
    can_bulk = (
        can_export and not (program.launch_managed and program.draft)
        and getattr(program, "solution_storage_mode", "legacy_project") != "solution"
    )
    if request.method == "POST":
        if not can_export:
            raise PermissionDenied("У вас нет доступа к массовым действиям этой программы.")
        if selection is None:
            return HttpResponseBadRequest("Проверьте выбранные фильтры.")
        return program_projects_bulk_action(request, program, selection)
    if selection is not None:
        rows = case_project_rows(
            program, field=field, selection=selection, include_status=can_export
        )
        page = Paginator(rows, PAGE_SIZE).get_page(request.GET.get("page"))
        results = ProjectCaseRowSerializer(page.object_list, many=True).data
        paging_query = urlencode({
            key: value for key, value in form.cleaned_data.items()
            if value and not (key in ("submission", "evaluation") and value == "all")
        })
    context = {
        **admin.site.each_context(request),
        "title": "Проекты программы",
        "program": program,
        "form": form,
        "cases_configured": bool(form.query_context["case_options"]),
        "can_filter_evaluation": can_export and program.is_competitive,
        "can_bulk": can_bulk,
        "export_url": reverse("admin:program_projects_export", args=[program.pk])
        if can_export and selection is not None
        else None,
        "page": page,
        "results": results,
        "paging_query": paging_query,
    }
    return render(request, "partner_programs/admin/program_projects.html", context)


@require_safe
def program_projects_export(request, object_id):
    program = _program_for_project_report(request.user, object_id)
    if not is_evaluation_manager(request.user, program):
        raise PermissionDenied("У вас нет доступа к выгрузке проектов этой программы.")
    field = get_program_case_field(program)
    form = _project_filters(request.GET, program, field)
    selection = form.selection() if form.is_valid() else None
    if selection is None:
        return HttpResponseBadRequest("Проверьте выбранные фильтры.")
    return case_projects_download(program=program, field=field, selection=selection)


@require_safe
def program_project_page(request, object_id, link_id):
    program = _program_for_project_report(request.user, object_id)
    field = get_program_case_field(program)
    links = case_project_rows(program, field=field, selection={"case_scope": "all"})
    link = get_object_or_404(links, pk=link_id)
    project = ProjectCaseRowSerializer(link).data
    can_manage = is_evaluation_manager(request.user, program)
    snapshot = program_link_fields(link.pk, request.user)
    evaluation = project_evaluation_detail(program, link.pk) if can_manage else None
    list_url = reverse("admin:program_projects_page", args=[program.pk])
    query = request.GET.urlencode()
    context = {
        **admin.site.each_context(request),
        "title": project["project"]["name"] or "Проект без названия",
        "program": program,
        "row": project,
        "cases_configured": bool(field and field.get_options_list()),
        "case_change_url": (
            reverse(ADMIN_CASE_CHANGE, args=[program.pk, link.pk])
            if field and field.get_options_list() and is_evaluation_manager(request.user, program)
            else ""
        ),
        "manual_submission_url": (
            reverse(ADMIN_MANUAL_SUBMISSION, args=[program.pk, link.pk])
            if program.is_competitive and not link.submitted and is_evaluation_manager(request.user, program)
            else ""
        ),
        "detach_url": (
            reverse(ADMIN_PROJECT_DETACH, args=[program.pk, link.pk])
            if is_evaluation_manager(request.user, program)
            else ""
        ),
        "submitted_at": link.datetime_submitted if link.submitted else None,
        "project_fields": snapshot["fields"],
        "team": project_team_snapshot(link) if can_manage else None,
        "evaluation": evaluation,
        "presentation_href": _safe_presentation_href(project["project"]["presentation_address"]),
        "list_url": f"{list_url}?{query}" if query else list_url,
        "can_view_project": request.user.has_perm("projects.view_project") or request.user.has_perm(
            "projects.change_project"
        ),
    }
    return render(request, "partner_programs/admin/program_project.html", context)
