"""Scoped organizer changes for evaluation and reminders on actual solutions."""

from django import forms
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from rest_framework.exceptions import APIException

from partner_programs.services.attention_actions import confirm_reminder, preview_reminder
from partner_programs.solution_constants import SOLUTION_AWAITING
from project_rates import solution_allocation, solution_assignments
from project_rates.program_experts import program_experts
from project_rates.workspace import target


EXPERT_ACTIONS = {
    "assignments": "Назначения экспертов на решения",
    "allocation": "Распределение решений",
    "quota": "Обязательное число оценок",
    "reminders": "Напомнить экспертам о решениях",
}


class ExpertSelection(forms.Form):
    expert = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    revision = forms.CharField(widget=forms.HiddenInput, max_length=64)
    solutions = forms.MultipleChoiceField(label="Назначенные решения", required=False)


class QuotaForm(forms.Form):
    required_evaluators = forms.IntegerField(
        label="Обязательное число оценок", min_value=1, max_value=1000
    )
    revision = forms.CharField(widget=forms.HiddenInput, max_length=64)


def assignment_form(request, program):
    raw = request.POST.get("expert") if request.method == "POST" else request.GET.get("expert")
    if not raw or not raw.isdecimal() or len(raw) > 16:
        return None, None
    expert = solution_assignments.expert_for(program, int(raw))
    frame = solution_assignments.assignment_options(program, expert)
    options = [
        row for row in frame["solutions"]
        if row["assigned"] or (row["submitted"] and not row["own_team"] and row["eligible"])
    ]
    form = ExpertSelection(
        request.POST if request.method == "POST" else None,
        initial={
            "expert": expert.pk,
            "revision": frame["revision"],
            "solutions": [row["solution_id"] for row in options if row["assigned"]],
        },
    )
    form.fields["solutions"].choices = [
        (row["solution_id"], row["name"] + (" · Сохранены оценки" if row["protected"] else ""))
        for row in options
    ]
    return expert, form


def evaluation_command(request, admin_site, program, action, *, management_url):
    if not program.is_competitive or action == "reminders" and not program.is_distributed_evaluation:
        raise Http404
    posted = request.POST if request.method == "POST" else None
    apply = posted is not None and posted.get("stage") == "apply"
    experts = program_experts(program.pk).select_related("user").order_by("user__last_name", "pk")
    form, preview, expert, problem, token = None, None, None, None, None
    try:
        if action == "assignments":
            expert, form = assignment_form(request, program)
            if form is not None and form.is_valid():
                data = form.cleaned_data
                solution_assignments.save_assignments(
                    program_id=program.pk, actor=request.user, expert_id=expert.pk,
                    expected_revision=data["revision"], solution_ids=[int(value) for value in data["solutions"]],
                )
                messages.success(request, "Назначения сохранены.")
                return redirect(request.path + f"?expert={expert.pk}")
        elif action == "quota":
            form = QuotaForm(posted, initial={
                "revision": solution_assignments.revision(program),
                "required_evaluators": target(program),
            })
            if form.is_valid():
                data = form.cleaned_data
                if apply:
                    solution_allocation.save_quota(program_id=program.pk, actor=request.user, **data)
                    messages.success(request, "Обязательное число оценок сохранено.")
                    return redirect(request.path)
                preview = solution_allocation.quota_preview(program, data["required_evaluators"])
        else:
            form = forms.Form(None if apply else posted)
            if not apply:
                form.fields["solutions"] = forms.ModelMultipleChoiceField(
                    label="Сданные решения",
                    queryset=program.solutions.filter(status="submitted").order_by("name", "pk"),
                )
                if action == "allocation":
                    form.fields["expert_ids"] = forms.ModelMultipleChoiceField(
                        label="Эксперты", queryset=experts.exclude(is_organizer=True)
                    )
                    form.fields["revision"] = forms.CharField(
                        widget=forms.HiddenInput, max_length=64,
                        initial=solution_assignments.revision(program),
                    )
            if apply:
                token_form = forms.Form(posted)
                token_form.fields["token"] = forms.CharField(max_length=500000)
                if token_form.is_valid():
                    if action == "allocation":
                        solution_allocation.apply_allocation(
                            program_id=program.pk, actor=request.user,
                            plan_token=token_form.cleaned_data["token"],
                        )
                        messages.success(request, "Решения распределены.")
                    else:
                        confirm_reminder(program, SOLUTION_AWAITING, request.user, token_form.cleaned_data["token"])
                        messages.success(request, "Напоминания поставлены в очередь.")
                    return redirect(request.path)
                problem = "Сначала проверьте изменения."
            elif form.is_valid():
                data = form.cleaned_data
                solution_ids = list(data["solutions"].values_list("pk", flat=True))
                if len(solution_ids) > 10000:
                    problem = "Выберите до 10 000 решений."
                elif action == "allocation":
                    preview = solution_allocation.preview_allocation(
                        program_id=program.pk, actor=request.user,
                        data={
                            "revision": data["revision"], "solution_ids": solution_ids,
                            "expert_ids": list(data["expert_ids"].values_list("pk", flat=True)),
                        },
                    )
                    if preview["assignments"] and not preview["shortages"]:
                        token = preview["plan_token"]
                else:
                    preview = preview_reminder(
                        program, SOLUTION_AWAITING, request.user,
                        {"search": "", "selection": {"mode": "selected", "ids": solution_ids, "excluded_ids": []}},
                    )
                    token = preview["token"]
    except APIException as error:
        problem = (
            error.payload["detail"] if hasattr(error, "payload")
            else "Проверьте выбранные решения, настройки программы и повторите действие."
        )
    return TemplateResponse(
        request, "partner_programs/admin/solution_expert_action.html",
        {
            **admin_site.each_context(request), "title": EXPERT_ACTIONS[action],
            "program": program, "action": action, "management_url": management_url,
            "form": form, "preview": preview, "problem": problem, "token": token,
            "experts": experts if action == "assignments" else (),
            "expert": expert,
        },
    )
