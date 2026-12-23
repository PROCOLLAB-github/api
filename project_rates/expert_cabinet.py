"""Read projection of the current expert's actual assignments; no new scoring states."""

from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.utils import timezone

from partner_programs.models import PartnerProgramProject
from partner_programs.services.project_assignment_analytics import (
    annotated_assignment_queryset,
)
from partner_programs.services.project_case_analytics import project_case_links
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.project_filters import get_filterable_program_fields
from partner_programs.utils import filter_program_projects_by_field_name
from project_rates.assignment_progress import completed_assignment_ids
from project_rates.models import ProjectScore
from project_rates.program_experts import evaluation_programs
from project_rates.project_scoring import project_scoring_blocker
from projects.models import Collaborator


def cabinet_projects(
    user, query, program_ids=None, *, as_applications=False, project_filters=None
):
    own = annotated_assignment_queryset().filter(
        expert__user=user,
        partner_program_id__in=evaluation_programs(user).values("pk"),
    )
    if program_ids is not None:
        own = own.filter(partner_program_id__in=program_ids)
    linked = PartnerProgramProject.objects.filter(
        partner_program_id=OuterRef("partner_program_id"),
        project_id=OuterRef("project_id"),
    )
    visible = own.filter(project__draft=False).filter(Exists(linked))
    completed_ids = completed_assignment_ids(visible)
    completed = len(completed_ids)
    visible_count = visible.count()
    pending = visible_count - completed
    unavailable = own.count() - visible_count
    selected = (
        visible.filter(pk__in=completed_ids)
        if query["status"] == "completed"
        else visible.exclude(pk__in=completed_ids)
    )
    if query.get("program_id"):
        selected = selected.filter(partner_program_id=query["program_id"])
    if query.get("q"):
        selected = selected.filter(project__name__icontains=query["q"])
    if project_filters is not None:
        selected = selected.filter(project_filters)
    count = selected.count()
    scores = (
        ProjectScore.objects.filter(
            project_id=OuterRef("project_id"),
            criteria__partner_program_id=OuterRef("partner_program_id"),
        )
        .order_by()
        .values("project_id")
        .annotate(total=Count("user_id", distinct=True))
    )
    own_scores = ProjectScore.objects.filter(
        project_id=OuterRef("project_id"),
        criteria__partner_program_id=OuterRef("partner_program_id"),
        user_id=user.pk,
    )
    selected = selected.annotate(
        cabinet_rated_count=Subquery(scores.values("total")[:1]),
        cabinet_program_link_id=Subquery(linked.order_by("pk").values("pk")[:1]),
        cabinet_has_scores=Exists(own_scores),
        cabinet_own_team=Exists(
            Collaborator.objects.filter(
                project_id=OuterRef("project_id"), user_id=user.pk
            )
        ),
    ).select_related("partner_program", "project")
    offset, limit = query["offset"], query["limit"]
    end = offset + limit
    selected = selected.order_by(
        F("partner_program__datetime_evaluation_ends").asc(nulls_last=True),
        "partner_program_id",
        "project__name",
        "pk",
    )
    if as_applications:
        # Preserve the case-insensitive ordering used by the applications endpoint.
        assignments = sorted(
            selected,
            key=lambda row: (
                row.partner_program.datetime_evaluation_ends is None,
                row.partner_program.datetime_evaluation_ends,
                row.partner_program_id,
                row.project.name.casefold(),
                row.pk,
            ),
        )[offset:end]
    else:
        assignments = list(selected[offset:end])
    programs = {a.partner_program_id: a.partner_program for a in assignments}
    cases = {}
    for program in programs.values():
        cases.update(
            {
                (program.pk, project_id): name
                for project_id, name in project_case_links(
                    program, field=get_program_case_field(program)
                )
                .filter(project_id__in=[a.project_id for a in assignments])
                .values_list("project_id", "case_name")
            }
        )
    now = timezone.now()
    rows = []
    for assignment in assignments:
        program, project = assignment.partner_program, assignment.project
        reason = project_scoring_blocker(
            program,
            now=now,
            has_criteria=assignment.criteria_total > 0,
            submitted=assignment.project_submitted,
            own_team=project.leader_id == user.pk or assignment.cabinet_own_team,
            rated_count=assignment.cabinet_rated_count or 0,
            has_own_scores=assignment.cabinet_has_scores,
        )
        rows.append(
            {
                "assignment_id": assignment.pk,
                "project_id": project.pk,
                "program_id": program.pk,
                "name": project.name,
                "case_name": cases.get((program.pk, project.pk)),
                "is_completed": assignment.pk in completed_ids,
                "can_rate": reason is None,
                "blocked_reason": reason,
            }
        )
    if as_applications:
        link_ids = {row.pk: row.cabinet_program_link_id for row in assignments}
        rows = [
            {
                "application": {
                    "kind": "legacy_project",
                    "program_id": row["program_id"],
                    "project_id": row["project_id"],
                    "program_link_id": link_ids[row["assignment_id"]],
                    "name": row["name"],
                },
                "assignment_id": row["assignment_id"],
                "program": {
                    "id": row["program_id"],
                    "name": programs[row["program_id"]].name,
                },
                "deadline": programs[row["program_id"]].datetime_evaluation_ends.isoformat()
                if programs[row["program_id"]].datetime_evaluation_ends else None,
                "case_name": row["case_name"],
                "is_completed": row["is_completed"],
                "can_rate": row["can_rate"],
                "blocked_reason": row["blocked_reason"],
            }
            for row in rows
        ]
    return {
        "count": count,
        "limit": limit,
        "offset": offset,
        "pending": pending,
        "completed": completed,
        "unavailable": unavailable,
        "results": rows,
    }


def cabinet_applications(user, query):
    filters = query.get("filters")
    project_filters = None
    if filters:
        project_filters = Q(pk__in=[])
        program = evaluation_programs(user).filter(pk=query["program_id"]).first()
        if program is not None:
            fields = get_filterable_program_fields(program).filter(
                field_type__in=("select", "radio", "checkbox"), name__in=filters
            )
            if set(fields.values_list("name", flat=True)) == filters.keys():
                links = filter_program_projects_by_field_name(program, filters)
                project_filters = Q(project_id__in=links.values("project_id"))
    return cabinet_projects(
        user,
        query,
        as_applications=True,
        project_filters=project_filters,
    )
