"""Completion of a Solution score includes the recorded optional text field."""
from project_rates.evaluation_math import evaluation_totals as aggregate_totals, valid_score


def complete_values(criteria, values):
    return bool(criteria) and all(
        criterion.pk in values and valid_score(criterion, values[criterion.pk])
        for criterion in criteria
    )


def evaluation_totals(criteria, values_by_user):
    return aggregate_totals(criteria, values_by_user, completion=complete_values)
