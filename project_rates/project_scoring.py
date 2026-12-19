from django.db.models import Q


SUBMITTED_PROJECT = Q(submitted=True, project__draft=False)


def submission_eligible_links(links):
    return links.filter(Q(submitted=True) | Q(partner_program__is_competitive=False))


def scoring_eligible_links(links):
    return submission_eligible_links(links).filter(project__draft=False)


def has_required_submission(program, submitted):
    return submitted or not program.is_competitive


def project_scoring_blocker(
    program, *, now, has_criteria, submitted, own_team, rated_count, has_own_scores
):
    """The assigned-project screen and its versioned write share these rules."""
    if program.datetime_evaluation_ends and now > program.datetime_evaluation_ends:
        return "Срок оценивания завершён."
    if not has_criteria:
        return "Критерии не настроены."
    if not has_required_submission(program, submitted):
        return "Проект ещё не сдан."
    if own_team:
        return "Нельзя оценивать проект своей команды."
    if (
        program.max_project_rates
        and rated_count >= program.max_project_rates
        and not has_own_scores
    ):
        return "Лимит оценок достигнут."
    return None
