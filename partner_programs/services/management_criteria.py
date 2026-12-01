"""Atomic editing of the shared program criteria, before the first score."""

import math
from collections.abc import Mapping

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from partner_programs.models import PartnerProgram
from partner_programs.services.evaluation_access import managed_program
from project_rates.criteria_policy import CriteriaConflict, definitions, locked, revision
from project_rates.models import Criteria

SUPPORTED_TYPES = ("int", "bool", "str")


class StrictSerializer(serializers.Serializer):
    default_error_messages = {"invalid": "Ожидается объект с полями."}

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown = data.keys() - self.fields.keys()
            if unknown:
                raise serializers.ValidationError(
                    {key: "Поле не поддерживается." for key in sorted(unknown)}
                )
        return super().to_internal_value(data)


class CriterionWrite(StrictSerializer):
    id = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=1,
        error_messages={
            "invalid": "Укажите ID критерия.",
            "min_value": "ID критерия должен быть положительным.",
            "max_string_length": "Слишком длинный ID критерия.",
        },
    )
    name = serializers.CharField(
        max_length=50,
        trim_whitespace=False,
        error_messages={
            "required": "Укажите название критерия.",
            "null": "Укажите название критерия.",
            "blank": "Укажите название критерия.",
            "invalid": "Введите название текстом.",
            "max_length": "Название должно содержать не больше 50 символов.",
        },
    )
    description = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        default="",
        max_length=4000,
        trim_whitespace=False,
        error_messages={
            "invalid": "Введите описание текстом.",
            "max_length": "Описание должно содержать не больше 4000 символов.",
        },
    )
    type = serializers.ChoiceField(
        choices=(*SUPPORTED_TYPES, "float"),
        error_messages={
            "required": "Укажите тип критерия.",
            "null": "Укажите тип критерия.",
            "invalid_choice": "Выберите допустимый тип критерия.",
        },
    )
    min_value = serializers.FloatField(
        allow_null=True,
        error_messages={
            "required": "Укажите минимум или оставьте значение пустым.",
            "invalid": "Укажите число.",
            "max_string_length": "Слишком длинное число.",
        },
    )
    max_value = serializers.FloatField(
        allow_null=True,
        error_messages={
            "required": "Укажите максимум или оставьте значение пустым.",
            "invalid": "Укажите число.",
            "max_string_length": "Слишком длинное число.",
        },
    )


class CriteriaWrite(StrictSerializer):
    expected_updated_at = serializers.DateTimeField(
        error_messages={
            "required": "Обновите страницу с критериями.",
            "null": "Обновите страницу с критериями.",
            "invalid": "Неверная дата обновления. Обновите страницу с критериями.",
        }
    )
    expected_revision = serializers.CharField(
        max_length=64,
        error_messages={
            "required": "Обновите страницу с критериями.",
            "blank": "Обновите страницу с критериями.",
            "null": "Обновите страницу с критериями.",
            "invalid": "Обновите страницу с критериями.",
            "max_length": "Обновите страницу с критериями.",
        },
    )
    criteria = CriterionWrite(
        many=True,
        max_length=100,
        error_messages={
            "required": "Передайте список критериев.",
            "null": "Передайте список критериев.",
            "not_a_list": "Передайте список критериев.",
            "max_length": "Допускается не больше 100 критериев.",
        },
    )

    def validate_criteria(self, rows):
        ids = [r["id"] for r in rows if r.get("id") is not None]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Критерии не должны повторяться.")
        return rows


def criteria_data(program):
    rows = definitions(program)
    return {
        "updated_at": program.datetime_updated,
        "revision": revision(program, rows=rows),
        "locked": locked(program),
        # Historical scores have no timestamps; do not present the backfill date as first score.
        "supported_types": SUPPORTED_TYPES,
        "criteria": rows,
    }


@transaction.atomic
def save_criteria(program_id, user, payload, *, expected_version=None):
    program = managed_program(program_id, user, lock=True)
    if locked(program):
        raise CriteriaConflict(
            "criteria_locked",
            "В программе уже сохранена первая оценка. Критерии больше нельзя менять.",
        )
    serializer = CriteriaWrite(data=payload)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if (
        data["expected_updated_at"] != program.datetime_updated
        or data["expected_revision"] != revision(program)
        or (
            expected_version is not None
            and expected_version != program.evaluation_criteria_version
        )
    ):
        raise CriteriaConflict(
            "stale_criteria", "Настройки изменены. Обновите действующие критерии."
        )
    existing = {c.pk: c for c in program.criterias.all()}
    keep = []
    for row in data["criteria"]:
        pk = row.pop("id", None)
        old = existing.get(pk)
        if pk is not None and old is None:
            raise serializers.ValidationError(
                {"criteria": "Критерий не принадлежит этой программе."}
            )
        unchanged = old and all(getattr(old, key) == value for key, value in row.items())
        if not unchanged:
            row["name"] = row["name"].strip()
            if not row["name"]:
                raise serializers.ValidationError(
                    {"criteria": "Укажите название критерия."}
                )
            if row["type"] not in SUPPORTED_TYPES:
                raise serializers.ValidationError(
                    {"criteria": "Дробный критерий можно только сохранить без изменений."}
                )
            low, high = row["min_value"], row["max_value"]
            if row["type"] == "int":
                if (
                    any(
                        v is None or not math.isfinite(v) or not v.is_integer()
                        for v in (low, high)
                    )
                    or low > high
                ):
                    raise serializers.ValidationError(
                        {
                            "criteria": "Укажите целые минимум и максимум. Максимум не меньше минимума."
                        }
                    )
            elif low is not None or high is not None:
                raise serializers.ValidationError(
                    {"criteria": "Шкала доступна только для баллов."}
                )
        if old:
            if not unchanged:
                Criteria.objects.filter(pk=pk).update(**row)
            keep.append(pk)
        else:
            keep.append(Criteria.objects.create(partner_program=program, **row).pk)
    program.criterias.exclude(pk__in=keep).delete()
    program.evaluation_criteria_version += 1
    program.datetime_updated = timezone.now()
    PartnerProgram.objects.filter(pk=program.pk).update(
        evaluation_criteria_version=program.evaluation_criteria_version,
        datetime_updated=program.datetime_updated,
    )
    return criteria_data(program)
