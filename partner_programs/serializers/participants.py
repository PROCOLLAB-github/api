from rest_framework import serializers

from partner_programs.serializers.project_analytics_attention import (
    ProjectAnalyticsAttentionQuerySerializer,
)


REGION_SCOPES = (
    ("all", "Все регионы"),
    ("selected", "Выбранный регион"),
    ("without_region", "Без региона"),
)
ACTIVITY_MODES = (
    ("all", "Любая активность"),
    ("period", "За период"),
    ("active", "С активностью"),
    ("inactive", "Без активности"),
    ("never", "Никогда не заходили"),
)
PARTICIPANT_ORDERS = (
    ("registration", "Сначала ранние регистрации"),
    ("activity_asc", "Сначала менее активные"),
    ("activity_desc", "Сначала более активные"),
)

CHOICE_ERRORS = {
    "invalid_choice": "Выберите значение из списка.",
    "null": "Выберите значение из списка.",
}
DATE_ERRORS = {
    "invalid": "Введите дату в формате ГГГГ-ММ-ДД.",
    "null": "Введите дату в формате ГГГГ-ММ-ДД.",
    "datetime": "Укажите только дату без времени.",
}


class ParticipantFilters(serializers.Serializer):
    region_scope = serializers.ChoiceField(
        choices=REGION_SCOPES, default="all", error_messages=CHOICE_ERRORS,
    )
    region = serializers.CharField(
        required=False, max_length=255,
        error_messages={
            "blank": "Выберите регион.",
            "null": "Выберите регион.",
            "invalid": "Введите название региона.",
            "max_length": "Название региона не должно превышать 255 знаков.",
        },
    )
    activity = serializers.ChoiceField(
        choices=ACTIVITY_MODES, default="all", error_messages=CHOICE_ERRORS,
    )
    order = serializers.ChoiceField(
        choices=PARTICIPANT_ORDERS, required=False, error_messages=CHOICE_ERRORS,
    )
    activity_from = serializers.DateField(required=False, error_messages=DATE_ERRORS)
    activity_to = serializers.DateField(required=False, error_messages=DATE_ERRORS)

    def validate(self, attrs):
        if attrs["region_scope"] == "selected" and not attrs.get("region"):
            raise serializers.ValidationError({"region": "Выберите регион."})
        if attrs["region_scope"] != "selected" and attrs.get("region"):
            raise serializers.ValidationError(
                {"region": "Чтобы выбрать регион, укажите «Выбранный регион»."}
            )
        start, end = attrs.get("activity_from"), attrs.get("activity_to")
        if attrs["activity"] == "period":
            if not (start or end):
                raise serializers.ValidationError(
                    {"activity_from": "Укажите начало или конец периода."}
                )
            if start and end and start > end:
                raise serializers.ValidationError(
                    {"activity_to": "Конец периода раньше начала."}
                )
        elif start or end:
            raise serializers.ValidationError(
                {"activity": "Даты можно указать только для периода активности."}
            )
        return attrs


class ParticipantListQuery(ParticipantFilters, ProjectAnalyticsAttentionQuerySerializer):
    pass


class ParticipantExportSelection(serializers.Serializer):
    selected_participant_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=2**63 - 1),
        required=False,
        allow_empty=False,
        max_length=10000,
    )
    excluded_participant_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=2**63 - 1),
        required=False,
        allow_empty=False,
        max_length=10000,
    )

    def validate(self, attrs):
        if len(attrs) > 1:
            raise serializers.ValidationError(
                "Укажите выбранных участников или исключения."
            )
        return {key: sorted(set(ids)) for key, ids in attrs.items()}
