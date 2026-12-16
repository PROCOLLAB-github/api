from django import forms
from django.contrib import admin
from django.core.paginator import Paginator
from django.http import Http404, JsonResponse, QueryDict
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from partner_programs.serializers.participants import (
    ACTIVITY_MODES,
    CHOICE_ERRORS,
    PARTICIPANT_ORDERS,
    REGION_SCOPES,
    ParticipantExportSelection,
    ParticipantFilters,
)
from partner_programs.services import participant_export_jobs as jobs
from partner_programs.services.program_registrations import (
    filter_participant_rows,
    participant_region_options,
    registration_participant_name,
    registration_queryset,
    with_participant_region,
)


class ParticipantExportForm(forms.Form):
    search = forms.CharField(
        label="Имя или почта участника", max_length=jobs.MAX_SEARCH_LENGTH, required=False,
        widget=forms.TextInput(attrs={"class": "vTextField"}),
        error_messages={"max_length": "Сократите запрос до %(limit_value)d знаков."},
    )
    region_scope = forms.ChoiceField(
        label="Регионы", choices=REGION_SCOPES, required=False, error_messages=CHOICE_ERRORS,
    )
    region = forms.CharField(label="Регион", required=False, widget=forms.Select)
    activity = forms.ChoiceField(
        label="Активность", choices=ACTIVITY_MODES, required=False, error_messages=CHOICE_ERRORS,
    )
    activity_from = forms.CharField(
        label="Активность с (МСК)", required=False, widget=forms.DateInput(attrs={"type": "date"}),
    )
    activity_to = forms.CharField(
        label="Активность по (МСК)", required=False, widget=forms.DateInput(attrs={"type": "date"}),
    )
    order = forms.ChoiceField(
        label="Порядок",
        choices=(("", "Порядок по умолчанию"), *PARTICIPANT_ORDERS),
        required=False,
        error_messages=CHOICE_ERRORS,
    )

    def __init__(self, *args, regions, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["region"].widget.choices = [
            ("", "Выберите регион"), *((region, region) for region in regions),
        ]

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        filters = ParticipantFilters(data={key: value for key, value in cleaned.items() if value})
        if not filters.is_valid():
            for field, errors in filters.errors.items():
                for error in errors:
                    self.add_error(field, error)
            return cleaned
        return {**filters.validated_data, "search": cleaned["search"]}


def _admin_job_context(job):
    if job is None:
        return None
    messages = {
        jobs.QUEUED: "Подготавливаем Excel…",
        jobs.READY: "Excel готов к скачиванию.",
        jobs.FAILED: "Не удалось подготовить Excel. Попробуйте ещё раз.",
        jobs.EXPIRED: "Срок хранения файла истёк. Подготовьте Excel заново.",
    }
    return {**jobs.job_payload(job), "message": job.detail or messages[job.status]}


@require_http_methods(["GET", "HEAD", "POST"])
def participant_export_page(request, object_id, *, selection_required=False):
    program = jobs.get_export_program(request.user, object_id, jobs.ADMIN_SOURCE)
    job = jobs.latest_export_job(program, request.user, source=jobs.ADMIN_SOURCE)
    rows = with_participant_region(
        registration_queryset().filter(partner_program=program)
    ).only(
        "id", "user_id", "datetime_created", "user__first_name", "user__last_name",
        "user__patronymic", "user__email", "user__last_activity",
    )
    regions = participant_region_options(rows)
    initial = {"search": job.search, **jobs.saved_query(job)} if job else {}
    form = ParticipantExportForm(
        request.POST if request.method == "POST" else (
            request.GET if set(request.GET) - {"page"} else initial
        ),
        regions=regions,
    )
    page = None
    applied_filters = {}
    previous_page_url = next_page_url = None
    if form.is_valid():
        if request.method == "POST":
            mode = request.POST.get("export_mode")
            selection_key = {
                "selected": "selected_participant_ids",
                "excluded": "excluded_participant_ids",
            }.get(mode)
            selection = ParticipantExportSelection(
                data={selection_key: request.POST.getlist("participant_id")}
                if selection_key else {},
            )
            if selection_required != bool(selection_key) or (mode and not selection_key):
                form.add_error(None, "Выберите способ выгрузки.")
            elif selection.is_valid():
                try:
                    jobs.create_export_job(
                        program, request.user, source=jobs.ADMIN_SOURCE,
                        query=form.cleaned_data, selection=selection.validated_data,
                    )
                except jobs.ParticipantExportBusy as error:
                    form.add_error(None, str(error))
                else:
                    return redirect("admin:participant_export_page", object_id=object_id)
            else:
                form.add_error(None, "Выберите участников для выгрузки или исключения.")
        filtered = filter_participant_rows(rows, form.cleaned_data, default_order=("pk",))
        page = Paginator(filtered, 25).get_page(request.GET.get("page"))
        for row in page:
            row.participant_name = registration_participant_name(row)
        applied_filters = {field.name: field.value() for field in form if field.value()}
        page_query = QueryDict(mutable=True)
        page_query.update({"search": form.cleaned_data["search"], **applied_filters})
        if page.has_previous():
            page_query["page"] = page.previous_page_number()
            previous_page_url = f"?{page_query.urlencode()}"
        if page.has_next():
            page_query["page"] = page.next_page_number()
            next_page_url = f"?{page_query.urlencode()}"
    context = {
        **admin.site.each_context(request),
        "title": "Выгрузка участников и анкет",
        "program": program,
        "form": form,
        "page": page,
        "applied_filters": applied_filters,
        "previous_page_url": previous_page_url,
        "next_page_url": next_page_url,
        "job": _admin_job_context(job),
    }
    return render(request, "partner_programs/admin/participant_export.html", context)


@require_safe
def participant_export_status(request, object_id, job_id):
    program = jobs.get_export_program(request.user, object_id, jobs.ADMIN_SOURCE)
    job = jobs.get_export_job(program, request.user, job_id, source=jobs.ADMIN_SOURCE)
    return JsonResponse(_admin_job_context(job))


@require_safe
def participant_export_download(request, object_id, job_id):
    program = jobs.get_export_program(request.user, object_id, jobs.ADMIN_SOURCE)
    job = jobs.get_export_job(program, request.user, job_id, source=jobs.ADMIN_SOURCE)
    if job.status != jobs.READY:
        raise Http404
    return jobs.export_download_response(job)
