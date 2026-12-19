"""Read-only legacy Project analytics, independent of the Application domain."""

from collections import Counter, defaultdict
from datetime import timedelta

from django.db.models import (
    Case,
    CharField,
    Count,
    Exists,
    F,
    IntegerField,
    Min,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from partner_programs.models import PartnerProgramProject, PartnerProgramUserProfile
from partner_programs.services.project_assignment_analytics import (
    annotated_assignment_queryset,
    build_assignments,
    build_delayed_experts,
)
from partner_programs.services.project_case_analytics import (
    build_project_case_analytics,
)
from project_rates.models import ProjectScore
from project_rates.project_scoring import SUBMITTED_PROJECT
from projects.models import Collaborator

ACTIVITY_DAYS = 30


def _participant_profiles(program_id):
    links = PartnerProgramProject.objects.filter(partner_program_id=program_id).order_by()
    collaborators = Collaborator.objects.filter(
        project__program_links__partner_program_id=program_id,
    ).order_by()
    memberships = {
        "is_leader": links.values("project__leader_id"),
        "is_submitted_leader": links.filter(submitted=True).values("project__leader_id"),
        "is_collaborator": collaborators.values("user_id"),
    }
    # Uncorrelated membership queries let PostgreSQL reuse the program's user sets.
    return PartnerProgramUserProfile.objects.filter(
        partner_program_id=program_id
    ).annotate(
        **{
            flag: Case(When(user_id__in=users, then=Value(True)), default=Value(False))
            for flag, users in memberships.items()
        }
    )


def _without_team_filter():
    return Q(user_id__isnull=False, is_leader=False, is_collaborator=False)


def participants_without_team_rows(program_id):
    return (
        _participant_profiles(program_id)
        .filter(_without_team_filter())
        .order_by()
        .values(
            "user_id",
            "user__first_name",
            "user__last_name",
            "user__avatar",
            "user__city",
        )
        .annotate(registered_at=Min("datetime_created"))
    )


def _visited_participant_filter():
    """Зарегистрированный пользователь с активностью или входом на платформу."""
    return Q(user_id__isnull=False) & (
        Q(user__last_activity__isnull=False) | Q(user__last_login__isnull=False)
    )


def _without_visit_filter():
    """Оба свидетельства посещения отсутствуют; онбординг не учитывается."""
    return Q(
        user_id__isnull=False,
        user__last_activity__isnull=True,
        user__last_login__isnull=True,
    )


def participants_without_visit_rows(program_id):
    """Тот же признак отсутствия посещения, что и в счётчике внимания."""
    return _unique_participant_rows(
        PartnerProgramUserProfile.objects.filter(partner_program_id=program_id).filter(
            _without_visit_filter()
        )
    )


def _unique_participant_rows(profiles):
    """Публичные поля уникального пользователя и его первая регистрация в программе."""
    return (
        profiles.order_by()
        .values(
            "user_id",
            "user__first_name",
            "user__last_name",
            "user__avatar",
            "user__city",
        )
        .annotate(registered_at=Min("datetime_created"))
    )


def _participant_metrics(program_id):
    profiles = _participant_profiles(program_id)
    participant = Q(user_id__isnull=False)
    return profiles.aggregate(
        registrations=Count("pk"),
        unique_participants=Count("user_id", filter=participant, distinct=True),
        visited_participants=Count(
            "user_id", filter=_visited_participant_filter(), distinct=True
        ),
        without_visit=Count("user_id", filter=_without_visit_filter(), distinct=True),
        with_team=Count(
            "user_id",
            filter=participant & (Q(is_leader=True) | Q(is_collaborator=True)),
            distinct=True,
        ),
        project_creators=Count(
            "user_id", filter=participant & Q(is_leader=True), distinct=True
        ),
        submitted_project_creators=Count(
            "user_id", filter=participant & Q(is_submitted_leader=True), distinct=True
        ),
    )


def _regions(queryset, *, field, identity):
    # Each identity has one stored value. Merge SQL groups after a Unicode trim,
    # preserving spelling/case and excluding tabs/newlines as well as plain spaces.
    groups = (
        queryset.values(field).annotate(total=Count(identity, distinct=True)).order_by()
    )
    counts = Counter()
    for group in groups:
        name = (group[field] or "").strip()
        if name:
            counts[name] += group["total"]
    items = [
        {"name": name, "count": count}
        for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return {"total": len(items), "items": items}


def _assignment_metrics(assignments):
    """Reuse shared statuses, with no second assignment query or completion rule."""
    metrics = {"total": 0, "pending": 0, "evaluated": 0}
    by_project = defaultdict(lambda: {"total": 0, "evaluated": 0})
    for assignment in assignments:
        project_id = assignment["project"]["id"]
        completed = assignment["status"] == "completed"
        metrics["total"] += 1
        metrics["evaluated" if completed else "pending"] += 1
        by_project[project_id]["total"] += 1
        by_project[project_id]["evaluated"] += int(completed)
    return metrics, by_project


def _evaluation_quota(program):
    """В открытом режиме достаточно первой оценки, в распределённом учитываем квоту."""
    if not program.is_distributed_evaluation:
        return None
    return program.required_evaluators or None


def project_evaluation_rows(program, rows=None):
    """Classify program project links with the organizer's completion rule."""
    if rows is None:
        rows = PartnerProgramProject.objects.filter(partner_program_id=program.pk)
    if program.is_distributed_evaluation:
        assignment_totals = (
            annotated_assignment_queryset(program.pk)
            .filter(project_id=OuterRef("project_id"))
            .order_by()
            .values("project_id")
            .annotate(
                total=Count("pk"),
                completed=Count("pk", filter=Q(is_completed=True)),
            )
        )
        rows = rows.annotate(
            assignments_total=Coalesce(
                Subquery(assignment_totals.values("total")[:1]), 0
            ),
            assignments_completed=Coalesce(
                Subquery(assignment_totals.values("completed")[:1]), 0
            ),
        )
        evaluated_status = Case(
            When(
                Q(assignments_total=0) | Q(assignments_completed=0),
                then=Value("awaiting_evaluation"),
            ),
            When(
                assignments_completed__lt=(
                    _evaluation_quota(program) or F("assignments_total")
                ),
                then=Value("partially_evaluated"),
            ),
            default=Value("evaluated"),
            output_field=CharField(),
        )
        waiting_reason = Case(
            When(assignments_total=0, then=Value("no_assignments")),
            When(
                assignments_completed=0,
                then=Value("no_completed_evaluations"),
            ),
            default=Value("partially_evaluated"),
            output_field=CharField(),
        )
    else:
        rows = rows.annotate(
            assignments_total=Value(None, output_field=IntegerField()),
            assignments_completed=Value(None, output_field=IntegerField()),
            has_program_score=Exists(
                ProjectScore.objects.filter(
                    project_id=OuterRef("project_id"),
                    criteria__partner_program_id=program.pk,
                )
            ),
        )
        evaluated_status = Case(
            When(has_program_score=True, then=Value("evaluated")),
            default=Value("awaiting_evaluation"),
            output_field=CharField(),
        )
        waiting_reason = Value("awaiting_first_evaluation", output_field=CharField())
    return rows.annotate(
        status=Case(
            When(submitted=False, then=Value("not_submitted")),
            When(SUBMITTED_PROJECT, then=evaluated_status),
            default=Value("not_applicable"),
            output_field=CharField(),
        ),
        reason=waiting_reason,
    )


def projects_awaiting_evaluation_rows(program):
    return (
        project_evaluation_rows(program)
        .filter(status__in=("awaiting_evaluation", "partially_evaluated"))
        .select_related("project", "project__leader")
        .only(
            "id",
            "project_id",
            "datetime_submitted",
            "project__name",
            "project__leader_id",
            "project__leader__id",
            "project__leader__first_name",
            "project__leader__last_name",
            "project__leader__avatar",
        )
    )


def projects_not_submitted_rows(program):
    rows = PartnerProgramProject.objects.filter(
        partner_program_id=program.pk, submitted=False
    )
    if not program.is_competitive:
        return rows.none()
    return rows.select_related("project", "project__leader").only(
        "id",
        "project_id",
        "datetime_created",
        "project__name",
        "project__leader_id",
        "project__leader__id",
        "project__leader__first_name",
        "project__leader__last_name",
        "project__leader__avatar",
    )


def _solution_metrics(program, assignments):
    rows = (
        PartnerProgramProject.objects.filter(partner_program_id=program.pk)
        .annotate(
            has_score=Exists(
                ProjectScore.objects.filter(
                    project_id=OuterRef("project_id"),
                    criteria__partner_program_id=program.pk,
                )
            )
        )
        .annotate(ready_for_evaluation=SUBMITTED_PROJECT)
        .values_list("project_id", "submitted", "ready_for_evaluation", "has_score")
    )
    metrics = {
        "created": 0,
        "not_submitted": 0,
        "submitted": 0,
        "eligible_for_evaluation": 0,
        "awaiting_evaluation": 0,
        "partially_evaluated": 0,
        "evaluated": 0,
    }
    for project_id, submitted, ready_for_evaluation, has_score in rows:
        metrics["created"] += 1
        if not submitted:
            metrics["not_submitted"] += 1
            continue
        metrics["submitted"] += 1
        if not ready_for_evaluation:
            continue
        metrics["eligible_for_evaluation"] += 1
        if not program.is_distributed_evaluation:
            state = "evaluated" if has_score else "awaiting_evaluation"
        else:
            assigned = assignments.get(project_id, {"total": 0, "evaluated": 0})
            if assigned["evaluated"] == 0:
                state = "awaiting_evaluation"
            elif assigned["evaluated"] < (_evaluation_quota(program) or assigned["total"]):
                state = "partially_evaluated"
            else:
                state = "evaluated"
        metrics[state] += 1
    return metrics


def _activity(program_id):
    today = timezone.localdate()
    start = today - timedelta(days=ACTIVITY_DAYS - 1)
    registrations = dict(
        PartnerProgramUserProfile.objects.filter(
            partner_program_id=program_id,
            datetime_created__date__range=(start, today),
        )
        .annotate(day=TruncDate("datetime_created"))
        .values("day")
        .annotate(total=Count("pk"))
        .values_list("day", "total")
    )
    submissions = dict(
        PartnerProgramProject.objects.filter(
            partner_program_id=program_id,
            submitted=True,
            datetime_submitted__date__range=(start, today),
        )
        .annotate(day=TruncDate("datetime_submitted"))
        .values("day")
        .annotate(total=Count("pk"))
        .values_list("day", "total")
    )
    return [
        {
            "date": day,
            "registrations": registrations.get(day, 0),
            "submitted_solutions": submissions.get(day, 0),
        }
        for day in (start + timedelta(days=offset) for offset in range(ACTIVITY_DAYS))
    ]


def build_project_analytics(program, *, now=None) -> dict:
    now = now if now is not None else timezone.now()
    participants = _participant_metrics(program.pk)
    assignment_details = build_assignments(program.pk, now=now, exclude_drafts=True)
    assignments, by_project = _assignment_metrics(assignment_details)
    solutions = _solution_metrics(program, by_project)
    cases = build_project_case_analytics(program)
    return {
        "summary": {
            "participants": {"total": participants["unique_participants"]},
            "projects": {"total": solutions["created"]},
            "experts": {"total": program.experts.count()},
            "regions": _regions(
                PartnerProgramProject.objects.filter(partner_program_id=program.pk),
                field="project__region",
                identity="project_id",
            ),
            "participant_regions": _regions(
                PartnerProgramUserProfile.objects.filter(
                    partner_program_id=program.pk, user_id__isnull=False
                ),
                field="user__city",
                identity="user_id",
            ),
        },
        "participant_funnel": participants,
        "solution_funnel": {
            key: solutions[key]
            for key in ("created", "not_submitted", "submitted", "evaluated")
        },
        "evaluation_status": {
            "mode": "distributed" if program.is_distributed_evaluation else "open",
            "max_evaluations_per_project": program.max_project_rates,
            "required_evaluators": _evaluation_quota(program),
            "assignments": assignments,
            "projects": {
                "submitted": solutions["eligible_for_evaluation"],
                "awaiting_evaluation": solutions["awaiting_evaluation"],
                "partially_evaluated": solutions["partially_evaluated"],
                "evaluated": solutions["evaluated"],
            },
        },
        "attention": {
            "participants_without_visit": participants["without_visit"],
            "participants_without_team": (
                participants["unique_participants"] - participants["with_team"]
            ),
            "projects_awaiting_evaluation": (
                solutions["awaiting_evaluation"] + solutions["partially_evaluated"]
            ),
            "projects_not_submitted": {
                "applicable": program.is_competitive,
                "total": solutions["not_submitted"] if program.is_competitive else 0,
            },
            "delayed_experts": (
                build_delayed_experts(
                    assignment_details,
                    evaluation_ends=program.datetime_evaluation_ends,
                    now=now,
                )
                if program.is_distributed_evaluation
                else {"total": 0, "items": []}
            ),
        },
        "activity": _activity(program.pk),
        "cases": cases,
    }
