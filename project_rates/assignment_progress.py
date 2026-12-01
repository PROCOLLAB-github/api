from collections import defaultdict

from django.db.models import Exists, OuterRef

from partner_programs.models import PartnerProgramProject
from project_rates.evaluation_math import complete_values
from project_rates.models import Criteria, ProjectScore
from project_rates.project_scoring import submission_eligible_links


def completed_assignment_ids(assignments):
    links = submission_eligible_links(
        PartnerProgramProject.objects.filter(
            partner_program_id=OuterRef("partner_program_id"),
            project_id=OuterRef("project_id"),
        )
    )
    eligible = assignments.filter(project__draft=False).filter(Exists(links)).order_by()
    rows = list(
        eligible.values_list("pk", "partner_program_id", "project_id", "expert__user_id")
    )
    if not rows:
        return set()

    criteria_by_program = defaultdict(list)
    for criterion in Criteria.objects.filter(
        partner_program_id__in={row[1] for row in rows}
    ):
        criteria_by_program[criterion.partner_program_id].append(criterion)

    matching_assignment = eligible.filter(
        partner_program_id=OuterRef("criteria__partner_program_id"),
        project_id=OuterRef("project_id"),
        expert__user_id=OuterRef("user_id"),
    )
    values_by_assignment = defaultdict(dict)
    for program, project, user, criterion, value in ProjectScore.objects.filter(
        Exists(matching_assignment)
    ).values_list(
        "criteria__partner_program_id", "project_id", "user_id", "criteria_id", "value"
    ):
        values_by_assignment[program, project, user][criterion] = value

    return {
        pk
        for pk, program, project, user in rows
        if (values := values_by_assignment.get((program, project, user)))
        and complete_values(criteria_by_program[program], values)
    }
