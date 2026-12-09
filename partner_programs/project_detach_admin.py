from django import forms
from django.contrib import admin, messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from partner_programs.admin_publication import _error_text, _russian_admin
from partner_programs.services import project_detach as service

ADMIN_PROJECT_DETACH = "admin:program_project_detach"


class DetachConfirmationForm(forms.Form):
    preview_token = forms.CharField(max_length=4000, widget=forms.HiddenInput)


@_russian_admin
@require_http_methods(["GET", "HEAD", "POST"])
def program_project_detach(request, object_id, link_id):
    target_url = reverse("admin:program_project_page", args=[object_id, link_id])
    error = ""
    if request.method == "POST":
        try:
            form = DetachConfirmationForm(request.POST)
            if not form.is_valid():
                raise service.StaleDetachPreview()
            service.apply_detach(
                object_id, link_id, request.user, form.cleaned_data["preview_token"]
            )
            messages.success(request, "Проект отвязан от программы.")
            return redirect("admin:program_projects_page", object_id)
        except service.StaleDetachPreview as exc:
            error = _error_text(exc.detail)

    return render(
        request,
        "partner_programs/admin/program_project_detach.html",
        {
            **admin.site.each_context(request),
            "title": "Отвязать проект от программы",
            "preview": service.preview_detach(object_id, link_id, request.user),
            "target_url": target_url,
            "error": error,
        },
        status=409 if error else 200,
    )
