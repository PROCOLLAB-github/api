def project_scoring_blocker(
    program, *, now, has_criteria, submitted, own_team, rated_count, has_own_scores
):
    """The assigned-project screen and its versioned write share these rules."""
    if program.datetime_evaluation_ends and now > program.datetime_evaluation_ends:
        return "Срок оценивания завершён."
    if not has_criteria:
        return "Критерии не настроены."
    if program.is_competitive and not submitted:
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
