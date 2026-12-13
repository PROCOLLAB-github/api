"""Protect the definitions behind the saved answers of existing projects."""

from django.core.exceptions import ValidationError

from partner_programs.constants import PROGRAM_CASE_FIELD_NAME
from partner_programs.project_form_policy import STANDARD_FIELDS


CHOICE_TYPES = {"select", "radio"}
OPTIONS_TYPES = CHOICE_TYPES | {"checkbox"}


def validate_project_field_evolution(previous, current):
    if previous and previous.name in STANDARD_FIELDS and current.field_type != previous.field_type:
        raise ValidationError({"field_type": "Нельзя изменить тип стандартного поля."})
    if (
        not previous
        or previous.name == PROGRAM_CASE_FIELD_NAME
        or not previous.values.exists()
    ):
        return
    if current.partner_program_id != previous.partner_program_id:
        raise ValidationError(
            {"partner_program": "Нельзя переносить поле с ответами в другую программу."}
        )
    if current.name != previous.name:
        raise ValidationError({"name": "Нельзя менять служебное имя поля с ответами."})
    if current.field_type != previous.field_type:
        raise ValidationError({"field_type": "Нельзя изменить тип поля с ответами."})
    if current.field_type in CHOICE_TYPES:
        removed = set(previous.get_options_list()) - set(current.get_options_list())
        if removed and previous.values.filter(value_text__in=removed).exists():
            raise ValidationError(
                {"options": "Нельзя удалять или переименовывать варианты с ответами."}
            )


def project_field_has_answers(field):
    return bool(field.pk and field.values.exists())


def validate_project_field_deletion(field):
    if field.name in STANDARD_FIELDS:
        raise ValidationError("Стандартное поле можно скрыть в форме проекта.")
    if project_field_has_answers(field):
        raise ValidationError("Нельзя удалить поле проекта с сохранёнными ответами.")
