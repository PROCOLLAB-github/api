from django import forms
from django.contrib import admin, messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from partner_programs.admin_publication import _error_text, _russian_admin
from partner_programs.services import project_manual_submission as service

ADMIN_MANUAL_SUBMISSION = "admin:program_project_manual_submission"


class SubmissionConfirmationForm(forms.Form):
    preview_token = forms.CharField(max_length=4000, widget=forms.HiddenInput)


@_russian_admin
@require_http_methods(["GET", "HEAD", "POST"])
def program_project_manual_submission(request, object_id, link_id):
    target_url = reverse("admin:program_project_page", args=[object_id, link_id])
    error = ""
    if request.method == "POST":
        try:
            form = SubmissionConfirmationForm(request.POST)
            if not form.is_valid():
                raise service.StaleSubmissionPreview()
            result = service.apply_manual_submission(
                object_id, link_id, request.user, form.cleaned_data["preview_token"]
            )
            message = (
                "Проект уже сдан." if result["already_submitted"] else "Проект сдан организатором."
            )
            messages.success(request, message)
            return redirect(target_url)
        except service.StaleSubmissionPreview as exc:
            error = _error_text(exc.detail)

    return render(
        request,
        "partner_programs/admin/program_project_manual_submission.html",
        {
            **admin.site.each_context(request),
            "title": "Сдать проект",
            "preview": service.preview_manual_submission(object_id, link_id, request.user),
            "target_url": target_url,
            "error": error,
        },
        status=409 if error else 200,
    )
