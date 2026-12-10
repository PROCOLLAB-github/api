"""Team limits for projects linked to a program."""

from projects.models import Collaborator


MIN_TEAM_SIZE = 1
MAX_TEAM_SIZE = 2_147_483_647
TEAM_LIMIT_FIELDS = ("legacy_team_min_size", "legacy_team_max_size")


def team_limit_errors(minimum, maximum):
    errors = {
        name: "Укажите целое число участников от 1."
        for name, value in zip(TEAM_LIMIT_FIELDS, (minimum, maximum))
        if value is not None and not MIN_TEAM_SIZE <= value <= MAX_TEAM_SIZE
    }
    if not errors and minimum is not None and maximum is not None and maximum < minimum:
        errors["legacy_team_max_size"] = "Максимум участников не может быть меньше минимума."
    return errors


def project_member_ids(project):
    return {
        project.leader_id,
        *Collaborator.objects.filter(project=project).values_list("user_id", flat=True),
    }


def team_submission_error(program, size):
    minimum, maximum = program.legacy_team_min_size, program.legacy_team_max_size
    if minimum is not None and size < minimum:
        return f"Для сдачи проекта в команде должно быть не меньше {minimum} участников с учётом лидера."
    if maximum is not None and size > maximum:
        return f"Для сдачи проекта в команде должно быть не больше {maximum} участников с учётом лидера."
    return None
