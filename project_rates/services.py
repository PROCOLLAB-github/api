from math import isfinite

from django.db import transaction
from django.db.models import Count, Prefetch, Q, QuerySet
from django.shortcuts import get_object_or_404
from django.utils import timezone

from rest_framework.exceptions import PermissionDenied, ValidationError

from partner_programs.models import PartnerProgram, PartnerProgramProject
from partner_programs.permissions import active_programs
from partner_programs.serializers import ProgramProjectFilterRequestSerializer
from partner_programs.utils import filter_program_projects_by_field_name
from projects.models import Collaborator, Project
from project_rates.criteria_policy import CriteriaConflict, mark_locked, revision
from project_rates.models import Criteria, ProjectExpertAssignment, ProjectScore
from project_rates.project_scoring import project_scoring_blocker
from project_rates.serializers import ProjectScoreCreateSerializer
from users.models import Expert
from vacancy.mapping import ProjectRatedParams, MessageTypeEnum
from vacancy.tasks import send_email


class MaxProjectRatesReached(Exception):
    def __init__(self, max_project_rates: int):
        self.max_project_rates = max_project_rates
        super().__init__("max project rates reached for this program")


class EvaluationDeadlinePassed(Exception):
    code = "evaluation_deadline_passed"
    detail = "Срок оценивания завершён."

    def __init__(self):
        super().__init__(self.detail)


def get_rate_program(program_id: int) -> PartnerProgram:
    return get_object_or_404(active_programs(PartnerProgram.objects.all()), pk=program_id)


def extract_project_rate_filters(method: str, data) -> dict:
    """
    Accept filters from JSON body to mirror /partner_programs/<id>/projects/filter/:
    {"filters": {"case": ["Кейс 1"]}}
    """
    if method != "POST":
        return {}

    body_filters = data.get("filters") if isinstance(data, dict) else {}
    return body_filters if isinstance(body_filters, dict) else {}


def get_projects_for_rate_queryset(
    *,
    program: PartnerProgram,
    user,
    field_filters: dict,
    assigned_only: bool = False,
) -> QuerySet[Project]:
    filters_serializer = ProgramProjectFilterRequestSerializer(
        data={"filters": field_filters}
    )
    filters_serializer.is_valid(raise_exception=True)
    validated_filters = filters_serializer.validated_data.get("filters", {})

    try:
        program_projects_qs = filter_program_projects_by_field_name(
            program, validated_filters
        )
    except ValueError as e:
        raise ValidationError({"filters": str(e)})

    project_ids = program_projects_qs.values_list("project_id", flat=True)

    scores_prefetch = Prefetch(
        "scores",
        queryset=ProjectScore.objects.filter(
            criteria__partner_program=program
        ).select_related("user"),
        to_attr="_program_scores",
    )

    projects_qs = Project.objects.filter(draft=False, id__in=project_ids)
    if program.is_distributed_evaluation or assigned_only:
        projects_qs = projects_qs.filter(
            expert_assignments__partner_program=program,
            expert_assignments__expert__user=user,
        )

    return (
        projects_qs.annotate(
            rated_count=Count(
                "scores__user",
                filter=Q(scores__criteria__partner_program=program),
                distinct=True,
            )
        )
        .prefetch_related(scores_prefetch)
        .distinct()
    )


def submit_project_scores(*, user, project_id: int, data) -> None:
    versioned = isinstance(data, dict)
    expected = data.get("expected_revision") if versioned else None
    scores = data.get("scores") if versioned else data
    if not isinstance(scores, list) or not all(isinstance(item, dict) for item in scores):
        raise ValidationError("Передайте оценки по критериям.")
    if versioned and (not isinstance(expected, str) or len(expected) != 64):
        raise ValidationError("Обновите форму, чтобы получить текущие критерии.")
    with transaction.atomic():
        rating_data, criteria_ids, program, link = _prepare_project_score_data(
            user=user, project_id=project_id, data=scores, versioned=versioned
        )
        if versioned and expected != revision(program):
            raise CriteriaConflict(
                "stale_criteria", "Форма изменилась. Обновите критерии."
            )

        serializer = ProjectScoreCreateSerializer(
            data=rating_data, criteria_to_get=criteria_ids, many=True
        )
        serializer.is_valid(raise_exception=True)
        _ensure_evaluation_deadline_open(program)

        scores_qs = ProjectScore.objects.filter(
            project_id=project_id,
            criteria__partner_program=program,
        )
        user_has_scores = scores_qs.filter(user_id=user.id).exists()

        rated_count = 0
        if program.max_project_rates:
            rated_count = scores_qs.values("user_id").distinct().count()
            if not user_has_scores and rated_count >= program.max_project_rates:
                raise MaxProjectRatesReached(program.max_project_rates)

        if versioned:
            criteria = list(program.criterias.order_by("pk"))
            blocker = project_scoring_blocker(
                program,
                now=timezone.now(),
                has_criteria=bool(criteria),
                submitted=link.submitted,
                own_team=link.project.leader_id == user.pk
                or Collaborator.objects.filter(
                    project_id=project_id, user_id=user.pk
                ).exists(),
                rated_count=rated_count,
                has_own_scores=user_has_scores,
            )
            if blocker:
                raise ValidationError(blocker)
            _validate_full_score(criteria, serializer.validated_data)

        ProjectScore.objects.bulk_create(
            [ProjectScore(**item) for item in serializer.validated_data],
            update_conflicts=True,
            update_fields=["value"],
            unique_fields=["criteria", "user", "project"],
        )
        mark_locked(program)
        if versioned:

            def notify_project_leader():
                _send_project_rated_email(project=link.project, program=program)

            transaction.on_commit(notify_project_leader, robust=True)

    if not versioned:
        project = Project.objects.select_related("leader").get(id=project_id)
        _send_project_rated_email(project=project, program=program)


def _ensure_evaluation_deadline_open(program: PartnerProgram) -> None:
    deadline = program.datetime_evaluation_ends
    if deadline is not None and timezone.now() > deadline:
        raise EvaluationDeadlinePassed


def _prepare_project_score_data(
    *, user, project_id: int, data, versioned=False
) -> tuple[list, list, PartnerProgram, PartnerProgramProject]:
    rating_data = [dict(criterion) for criterion in data]
    criteria_ids = [criterion.get("criterion_id") for criterion in rating_data]

    criteria_qs = Criteria.objects.filter(id__in=criteria_ids).select_related(
        "partner_program"
    )
    partner_program_ids = criteria_qs.values_list(
        "partner_program_id", flat=True
    ).distinct()
    if not criteria_qs.exists():
        if versioned:
            raise CriteriaConflict(
                "stale_criteria", "Форма изменилась. Обновите критерии."
            )
        raise ValueError("Criteria not found")
    if partner_program_ids.count() != 1:
        raise ValueError("All criteria must belong to the same program")

    program = (
        active_programs(PartnerProgram.objects.select_for_update())
        .filter(pk=partner_program_ids.first())
        .first()
    )
    if (
        program is None
        or not user.is_active
        or not Expert.objects.filter(user=user, programs=program).exists()
    ):
        if versioned:
            raise PermissionDenied("У вас нет доступа к оцениванию этой программы.")
        raise Expert.DoesNotExist

    for criterion in rating_data:
        criterion["user"] = user.id
        criterion["project"] = project_id
        criterion["criteria"] = criterion.pop("criterion_id", None)

    links = PartnerProgramProject.objects.filter(
        partner_program=program, project_id=project_id
    )
    if versioned:
        links = links.filter(project__draft=False)
    link = links.select_related("project").order_by("pk").first()
    if link is None:
        raise ValueError("Project is not linked to the program")

    if (
        program.is_distributed_evaluation or versioned
    ) and not ProjectExpertAssignment.objects.filter(
        partner_program=program,
        project_id=project_id,
        expert__user_id=user.id,
    ).exists():
        raise ValueError("you are not assigned to rate this project")

    return rating_data, criteria_ids, program, link


def _validate_full_score(criteria, rows):
    ids = [row["criteria"].pk for row in rows]
    allowed = {criterion.pk for criterion in criteria}
    required = {criterion.pk for criterion in criteria if criterion.type != "str"}
    given = set(ids)
    if not given or len(ids) != len(given) or given - allowed or required - given:
        raise ValidationError("Заполните все обязательные критерии без повторений.")
    for row in rows:
        kind = row["criteria"].type
        if kind == "str" and row.get("value") is None:
            row["value"] = ""
        if kind in {"int", "float"}:
            value = float(row["value"])
            if not isfinite(value) or (kind == "int" and not value.is_integer()):
                raise ValidationError("Проверьте формат числовых оценок.")


def _send_project_rated_email(*, project: Project, program: PartnerProgram) -> None:
    send_email.delay(
        ProjectRatedParams(
            message_type=MessageTypeEnum.PROJECT_RATED.value,
            user_id=project.leader.id,
            project_name=project.name,
            project_id=project.id,
            schema_id=2,
            program_name=program.name,
        )
    )
