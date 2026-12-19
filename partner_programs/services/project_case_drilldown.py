"""Read-only проекция связей выбранной программы для списка кейса и XLSX."""

from django.db.models import Count, IntegerField, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce

from projects.models import Collaborator

from .project_analytics import project_evaluation_rows
from .project_case_analytics import project_case_links


def case_project_rows(program, *, field, selection, include_status=False):
    links = project_case_links(program, field=field)
    if selection["case_scope"] == "selected":
        links = links.filter(case_name=selection["case_name"])
    elif selection["case_scope"] == "without_case":
        links = links.filter(case_name__isnull=True)

    if selection.get("search"):
        links = links.filter(project__name__icontains=selection["search"])
    submission = selection.get("submission", "all")
    if submission != "all":
        links = links.filter(submitted=submission == "submitted")
    evaluation = selection.get("evaluation", "all")
    if evaluation != "all" or (include_status and program.is_competitive):
        links = project_evaluation_rows(program, links)
    if evaluation == "evaluated":
        links = links.filter(status="evaluated")
    elif evaluation == "not_evaluated":
        links = links.exclude(status__in=("evaluated", "not_applicable"))
    if include_status and not program.is_competitive:
        links = links.annotate(status=Value("not_applicable"))
    presentation = selection.get("presentation", "all")
    if presentation == "present":
        links = links.filter(project__presentation_address__regex=r"\S")
    elif presentation == "missing":
        links = links.exclude(project__presentation_address__regex=r"\S")

    collaborators = (
        Collaborator.objects.filter(project_id=OuterRef("project_id"))
        .exclude(user_id=OuterRef("project__leader_id"))
        .order_by()
        .values("project_id")
        .annotate(total=Count("user_id", distinct=True))
        .values("total")
    )
    return (
        links.select_related("project", "project__leader")
        .only(
            "id",
            "project_id",
            "datetime_created",
            "submitted",
            "datetime_submitted",
            "project__id",
            "project__name",
            "project__draft",
            "project__presentation_address",
            "project__region",
            "project__leader_id",
            "project__leader__id",
            "project__leader__first_name",
            "project__leader__last_name",
        )
        .annotate(
            team_size=Coalesce(
                Subquery(collaborators, output_field=IntegerField()), Value(0)
            )
            + Value(1)
        )
        .order_by("datetime_created", "pk")
    )


def case_list_metadata(cases, selection):
    scope = selection["case_scope"]
    name = selection.get("case_name")
    metrics = None
    if scope == "without_case":
        metrics = cases["without_case"]
    elif scope == "selected":
        bucket = next(item for item in cases["items"] if item["name"] == name)
        metrics = {key: value for key, value in bucket.items() if key != "name"}
    return {
        "selection": {"scope": scope, "case_name": name},
        "cases_configured": cases["configured"],
        "submission_applicable": cases["submission_applicable"],
        "case_metrics": metrics,
        "total_count": cases["without_case"]["projects_total"]
        + sum(item["projects_total"] for item in cases["items"]),
    }
