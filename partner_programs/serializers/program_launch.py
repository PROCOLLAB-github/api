import math
from collections.abc import Mapping
from urllib.parse import urlsplit

from rest_framework import serializers

from partner_programs.models import PartnerProgram
from partner_programs.project_team_policy import MAX_TEAM_SIZE, TEAM_LIMIT_FIELDS
from partner_programs.services.program_launch import BASIC_FIELDS, DATE_FIELDS


class StrictInput(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unexpected = set(data) - set(self.fields)
            if unexpected:
                raise serializers.ValidationError(
                    {key: "Поле не поддерживается." for key in sorted(unexpected)}
                )
        return super().to_internal_value(data)


class HttpURLField(serializers.URLField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if urlsplit(value).scheme.lower() not in ("http", "https"):
            raise serializers.ValidationError("Укажите ссылку http или https.")
        return value


class ImageFramingField(serializers.JSONField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if value == {}:
            return value
        if not isinstance(value, dict) or set(value) != {"cover", "mobile_cover", "logo"}:
            raise serializers.ValidationError(
                "Укажите кадры обложки, мобильной обложки и логотипа."
            )
        for frame in value.values():
            if not isinstance(frame, dict) or set(frame) != {"x", "y", "zoom"}:
                raise serializers.ValidationError("Кадр должен содержать x, y и zoom.")
            for key, start, end in (("x", 0, 100), ("y", 0, 100), ("zoom", 1, 3)):
                coordinate = frame[key]
                if (
                    type(coordinate) not in (int, float)
                    or not start <= coordinate <= end
                    or not math.isfinite(coordinate)
                ):
                    raise serializers.ValidationError(
                        f"{key}: укажите число от {start} до {end}."
                    )
        return value


class SettingsInput(StrictInput):
    expected_updated_at = serializers.DateTimeField()

    def __init__(self, *args, section, **kwargs):
        super().__init__(*args, **kwargs)
        self.section = section

    def get_fields(self):
        fields = super().get_fields()
        if self.section == "dates":
            fields.update(
                {
                    key: serializers.DateTimeField(required=False, allow_null=True)
                    for key in DATE_FIELDS
                }
            )
            fields["confirm_reopen"] = serializers.BooleanField(
                required=False, default=False
            )
        else:
            fields.update(
                {
                    key: HttpURLField(
                        required=False,
                        allow_null=True,
                        allow_blank=True,
                        max_length=PartnerProgram._meta.get_field(key).max_length,
                    )
                    for key in BASIC_FIELDS
                    if key.endswith("_address")
                    or key in ("landing_url", "registration_link")
                }
            )
            fields.update(
                name=serializers.CharField(required=False, max_length=255),
                city=serializers.CharField(
                    required=False, allow_blank=True, max_length=255
                ),
                tag=serializers.CharField(
                    required=False, allow_blank=True, max_length=255
                ),
                description=serializers.CharField(
                    required=False, allow_blank=True, allow_null=True
                ),
                image_framing=ImageFramingField(required=False),
            )
            fields.update(
                {
                    key: serializers.IntegerField(
                        required=False, allow_null=True, max_value=MAX_TEAM_SIZE
                    )
                    for key in TEAM_LIMIT_FIELDS
                }
            )
        return fields

    def validate(self, attrs):
        allowed = DATE_FIELDS if self.section == "dates" else BASIC_FIELDS
        if not any(key in attrs for key in allowed):
            raise serializers.ValidationError("Нет изменённых полей.")
        return attrs


class CasesInput(StrictInput):
    expected_updated_at = serializers.DateTimeField()
    options = serializers.ListField(
        child=serializers.CharField(max_length=1000), max_length=100
    )

    def validate_options(self, options):
        if any("|" in option for option in options):
            raise serializers.ValidationError(
                "Символ | нельзя использовать в названии кейса."
            )
        if len({option.casefold() for option in options}) != len(options):
            raise serializers.ValidationError("Укажите уникальные названия кейсов.")
        return options
