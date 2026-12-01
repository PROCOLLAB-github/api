from django import forms
from django.contrib import admin
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from partner_programs.services import participant_export_jobs as jobs


class ParticipantExportForm(forms.Form):
    search = forms.CharField(
        label="Имя или почта участника", max_length=jobs.MAX_SEARCH_LENGTH, required=False,
        help_text="Оставьте поле пустым, чтобы выгрузить всех участников программы.",
        widget=forms.TextInput(attrs={"class": "vTextField"}),
    )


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
def participant_export_page(request, object_id):
    program = jobs.get_export_program(request.user, object_id, jobs.ADMIN_SOURCE)
    job = jobs.latest_export_job(program, request.user, source=jobs.ADMIN_SOURCE)
    form = ParticipantExportForm(initial={"search": job.search if job else ""})
    if request.method == "POST":
        form = ParticipantExportForm(request.POST)
        if form.is_valid():
            try:
                jobs.create_export_job(
                    program, request.user, source=jobs.ADMIN_SOURCE, search=form.cleaned_data["search"],
                )
            except jobs.ParticipantExportBusy as error:
                form.add_error(None, str(error))
            else:
                return redirect("admin:participant_export_page", object_id=object_id)
    context = {
        **admin.site.each_context(request),
        "title": "Выгрузка участников и анкет",
        "program": program,
        "form": form,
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
