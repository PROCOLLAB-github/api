"""Общие правила завершённости, баллов и мест для проектов."""

from decimal import Decimal, ROUND_HALF_UP, localcontext
from math import isfinite

from project_rates.validators import ProjectScoreValidator


def rounded(value):
    with localcontext() as context:
        # Legacy values are stored as strings and may use scientific notation.
        context.prec = max(context.prec, value.adjusted() + 4)
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def numeric(value):
    if value is not None:
        number = float(value)
        if isfinite(number):
            return number


def valid_score(criterion, value):
    try:
        ProjectScoreValidator.validate(
            criteria_type=criterion.type,
            value=value,
            criteria_min_value=criterion.min_value,
            criteria_max_value=criterion.max_value,
        )
        if criterion.type in ("int", "float"):
            number = Decimal(value)
            return (
                number.is_finite()
                and isfinite(float(number))
                and (criterion.type != "int" or number == number.to_integral_value())
            )
        return True
    except (TypeError, ValueError, ArithmeticError):
        return False


def complete_values(criteria, values):
    required = [criterion for criterion in criteria if criterion.type != "str"]
    if not required:
        return any(
            criterion.pk in values and valid_score(criterion, values[criterion.pk])
            for criterion in criteria
        )
    return all(
        criterion.pk in values and valid_score(criterion, values[criterion.pk])
        for criterion in required
    )


def evaluation_totals(criteria, values_by_user, *, completion=complete_values):
    """Сохраняет порядок округления существующего results_data, включая float totals."""
    numeric_criteria = [c for c in criteria if c.type in ("int", "float")]
    evaluations, totals = {}, {}
    for user_id, values in values_by_user.items():
        complete = completion(criteria, values)
        total = (
            sum(Decimal(values[c.pk]) for c in numeric_criteria)
            if complete and numeric_criteria
            else None
        )
        totals[user_id] = total
        evaluations[user_id] = dict(complete=complete, total=numeric(total))
    completed = [pk for pk, row in evaluations.items() if row["complete"]]
    score = (
        rounded(
            sum(
                Decimal(str(evaluations[pk]["total"]))
                if evaluations[pk]["total"] is not None
                else totals[pk]
                for pk in completed
            )
            / len(completed)
        )
        if completed and numeric_criteria
        else None
    )
    averages = {
        str(c.pk): numeric(
            rounded(
                sum(Decimal(values_by_user[pk][c.pk]) for pk in completed)
                / len(completed)
            )
        )
        for c in numeric_criteria
        if completed
    }
    maximum = (
        sum(Decimal(str(c.max_value)) for c in numeric_criteria)
        if numeric_criteria and all(c.max_value is not None for c in numeric_criteria)
        else None
    )
    return dict(
        evaluations=evaluations,
        completed=len(completed),
        score=numeric(score),
        averages=averages,
        maximum=numeric(maximum),
        has_numeric_criteria=bool(numeric_criteria),
    )


def assign_places(rows, identity_key):
    ready = sorted(
        [row for row in rows if row["ready"]],
        key=lambda row: (-row["score"], row["name"].lower(), row[identity_key]),
    )
    last_score, place = None, 0
    for index, row in enumerate(ready, 1):
        if row["score"] != last_score:
            place = index
        row["place"] = place
        last_score = row["score"]
