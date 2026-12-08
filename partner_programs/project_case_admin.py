from django import forms
from django.contrib import admin, messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import ValidationError

from partner_programs.admin_publication import _error_text, _russian_admin
from partner_programs.services import project_case_change as service

ADMIN_CASE_CHANGE = "admin:program_project_case_change"


class CaseChangeForm(forms.Form):
    case_name = forms.ChoiceField(label="Новый кейс")

    def __init__(self, *args, options, current, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["case_name"].choices = [
            ("", "Выберите кейс"),
            *((option, option) for option in options if option != current),
        ]


class CaseConfirmationForm(forms.Form):
    case_name = forms.CharField(max_length=1000, strip=False, widget=forms.HiddenInput)
    preview_token = forms.CharField(max_length=4000, widget=forms.HiddenInput)


@_russian_admin
@require_http_methods(["GET", "HEAD", "POST"])
def program_project_case_change(request, object_id, link_id):
    summary = service.case_settings(object_id, link_id, request.user)
    current = summary["current_case"]
    options = summary["case_options"]
    target_url = reverse("admin:program_project_page", args=[object_id, link_id])
    confirmation = request.method == "POST" and request.POST.get("action") == "apply"
    form = CaseChangeForm(
        request.POST if request.method == "POST" and not confirmation else None,
        options=options,
        current=current,
    )
    impact, error, status = None, "", 200
    if request.method == "POST":
        try:
            if confirmation:
                submitted = CaseConfirmationForm(request.POST)
                if not submitted.is_valid():
                    raise service.StaleCaseChange()
                payload = submitted.cleaned_data
                service.apply_case_change(
                    object_id, link_id, request.user, payload["case_name"], payload["preview_token"]
                )
                messages.success(request, "Кейс проекта изменён.")
                return redirect(target_url)
            if form.is_valid():
                impact = service.preview_case_change(
                    object_id, link_id, request.user, form.cleaned_data["case_name"]
                )
            else:
                status = 400
        except (ValidationError, service.StaleCaseChange) as exc:
            error, status = _error_text(exc.detail), exc.status_code

    return render(
        request,
        "partner_programs/admin/program_project_case.html",
        {
            **admin.site.each_context(request),
            "title": "Сменить кейс проекта",
            "project_name": summary["project_name"],
            "current_case": current,
            "has_alternative": any(option != current for option in options),
            "form": form,
            "impact": impact,
            "error": error,
            "target_url": target_url,
        },
        status=status,
    )
