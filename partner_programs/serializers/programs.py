from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework import serializers

from core.services import get_likes_count, get_links, get_views_count, is_fan
from courses.models import CourseContentStatus
from courses.services.access import resolve_course_availability
from partner_programs.models import (
    Application,
    PartnerProgram,
    PartnerProgramField,
    PartnerProgramFieldValue,
    PartnerProgramMaterial,
)
from partner_programs.services.native_registration import (
    has_published_registration,
    public_link,
)
from projects.models import Project
from projects.validators import validate_project

from .fields import PartnerProgramFieldValueUpdateSerializer

User = get_user_model()


class PartnerProgramApplicationPolicySerializer(serializers.Serializer):
    """Публичный read-only контракт правил создания Application."""

    participation_format = serializers.ChoiceField(
        choices=PartnerProgram.PARTICIPATION_FORMAT_CHOICES,
        read_only=True,
    )
    allowed_participation_modes = serializers.SerializerMethodField()
    team_min_size = serializers.IntegerField(read_only=True, allow_null=True)
    team_max_size = serializers.IntegerField(read_only=True, allow_null=True)
    datetime_application_ends = serializers.DateTimeField(
        read_only=True,
        allow_null=True,
    )
    is_application_deadline_passed = serializers.SerializerMethodField()

    def get_allowed_participation_modes(
        self,
        program: PartnerProgram,
    ) -> list[str]:
        # Клиенту нужны только финальные режимы; undecided остается состоянием
        # черновика и намеренно не участвует в выборе формата заявки.
        final_modes = (
            Application.PARTICIPATION_MODE_INDIVIDUAL,
            Application.PARTICIPATION_MODE_TEAM,
        )
        return [mode for mode in final_modes if program.allows_participation_mode(mode)]

    def get_is_application_deadline_passed(
        self,
        program: PartnerProgram,
    ) -> bool:
        return program.is_application_deadline_passed()


class PartnerProgramListSerializer(serializers.ModelSerializer):
    """Serializer for PartnerProgram model for list view."""

    likes_count = serializers.SerializerMethodField(method_name="count_likes")
    views_count = serializers.SerializerMethodField(method_name="count_views")
    short_description = serializers.SerializerMethodField(
        method_name="get_short_description"
    )
    is_user_liked = serializers.SerializerMethodField(method_name="get_is_user_liked")
    is_user_member = serializers.SerializerMethodField(method_name="get_is_user_member")
    registration_managed = serializers.SerializerMethodField()
    get_registration_managed = staticmethod(has_published_registration)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["registration_link"] = public_link(instance)
        return data

    def _get_user(self):
        user = self.context.get("user")
        if user:
            return user
        request = self.context.get("request")
        if request:
            return request.user
        return None

    def count_likes(self, program):
        return get_likes_count(program)

    def count_views(self, program):
        return get_views_count(program)

    def get_short_description(self, program):
        if not program.description:
            return ""
        return program.description[:125]

    def get_is_user_liked(self, obj):
        # fixme: copy-paste in every serializer...
        user = self._get_user()
        if user and user.is_authenticated:
            return is_fan(obj, user)
        return False

    def get_is_user_member(self, program):
        if hasattr(program, "is_user_member"):
            return bool(program.is_user_member)
        user = self._get_user()
        if not user or not user.is_authenticated:
            return False
        return program.users.filter(pk=user.pk).exists()

    class Meta:
        model = PartnerProgram
        fields = (
            "id",
            "name",
            "image_address",
            "image_framing",
            "short_description",
            "registration_link",
            "registration_managed",
            "datetime_registration_ends",
            "datetime_project_submission_ends",
            "datetime_evaluation_ends",
            "publish_projects_after_finish",
            "datetime_started",
            "datetime_finished",
            "views_count",
            "likes_count",
            "is_user_liked",
            "is_user_member",
        )


class PartnerProgramBaseSerializerMixin(serializers.ModelSerializer):
    """
    Базовый миксин для сериализаторов PartnerProgram,
    включает общие поля: materials и is_user_manager.
    """

    materials = serializers.SerializerMethodField()
    is_user_manager = serializers.SerializerMethodField()
    courses = serializers.SerializerMethodField()
    registration_link = serializers.SerializerMethodField()
    get_registration_link = staticmethod(public_link)
    registration_managed = serializers.SerializerMethodField()
    get_registration_managed = staticmethod(has_published_registration)
    application_policy = PartnerProgramApplicationPolicySerializer(
        source="*",
        read_only=True,
    )

    def get_fields(self):
        fields = super().get_fields()
        if not settings.NEXTGEN_SURFACE_ENABLED:
            fields.pop("application_policy", None)
        return fields

    def get_materials(self, program: PartnerProgram):
        materials = program.materials.all()
        return PartnerProgramMaterialSerializer(materials, many=True).data

    def get_is_user_manager(self, program: PartnerProgram) -> bool:
        user = self.context.get("user")
        return bool(user and program.is_manager(user))

    def get_courses(self, program: PartnerProgram) -> list[dict]:
        user = self.context.get("user")
        prefetched_courses = (
            getattr(program, "_prefetched_objects_cache", {}).get("courses")
            if hasattr(program, "_prefetched_objects_cache")
            else None
        )
        if prefetched_courses is None:
            related_courses = program.courses.exclude(
                status=CourseContentStatus.DRAFT
            ).order_by("id")
        else:
            related_courses = sorted(
                (
                    course
                    for course in prefetched_courses
                    if course.status != CourseContentStatus.DRAFT
                ),
                key=lambda course: course.id,
            )

        return [
            {
                "id": course.id,
                "title": course.title,
                "is_available": resolve_course_availability(course, user).is_available,
            }
            for course in related_courses
        ]

    class Meta:
        abstract = True


class PartnerProgramForMemberSerializer(PartnerProgramBaseSerializerMixin):
    """Serializer for PartnerProgram model for member of this program"""

    views_count = serializers.SerializerMethodField(method_name="count_views")
    links = serializers.SerializerMethodField(method_name="get_links")
    is_user_manager = serializers.SerializerMethodField(method_name="get_is_user_manager")
    welcome_acknowledged_at = serializers.SerializerMethodField()

    def count_views(self, program):
        return get_views_count(program)

    def get_links(self, program):
        # TODO: add caching here at least every 5 minutes, otherwise this will be heavy load
        # fixme: create LinksSerializer mb?
        return [link.link for link in get_links(program)]

    def get_is_user_liked(self, obj):
        # fixme: copy-paste in every serializer...
        user = self.context.get("user")
        if user:
            return is_fan(obj, user)
        return False

    def get_welcome_acknowledged_at(self, _program):
        program_user_profile = self.context.get("program_user_profile")
        return getattr(program_user_profile, "welcome_acknowledged_at", None)

    class Meta:
        model = PartnerProgram
        fields = (
            "id",
            "name",
            "tag",
            "description",
            "city",
            "links",
            "materials",
            "image_address",
            "cover_image_address",
            "presentation_address",
            "registration_link",
            "registration_managed",
            "views_count",
            "datetime_registration_ends",
            "datetime_project_submission_ends",
            "datetime_evaluation_ends",
            "publish_projects_after_finish",
            "is_user_manager",
            "welcome_acknowledged_at",
            "courses",
            "application_policy",
        )


class PartnerProgramForUnregisteredUserSerializer(PartnerProgramBaseSerializerMixin):
    """Serializer for PartnerProgram model for unregistered users in the program"""

    class Meta:
        model = PartnerProgram
        fields = (
            "id",
            "name",
            "tag",
            "city",
            "materials",
            "image_address",
            "cover_image_address",
            "advertisement_image_address",
            "presentation_address",
            "registration_link",
            "registration_managed",
            "datetime_registration_ends",
            "datetime_project_submission_ends",
            "datetime_evaluation_ends",
            "publish_projects_after_finish",
            "is_user_manager",
            "courses",
            "application_policy",
        )


class PartnerProgramNewUserSerializer(serializers.ModelSerializer):
    """Serializer for creating new user and register him to program."""

    program_data = serializers.JSONField(required=True)

    class Meta:
        model = User
        fields = (
            "email",
            "password",
            "first_name",
            "last_name",
            "patronymic",
            "program_data",
        )


class PartnerProgramUserSerializer(serializers.Serializer):
    program_data = serializers.JSONField(required=True)


class PartnerProgramDataSchemaSerializer(serializers.Serializer):
    data_schema = serializers.JSONField(required=True)


class UserProgramsSerializer(serializers.ModelSerializer):
    class Meta:
        model = PartnerProgram
        fields = [
            "id",
            "name",
            "tag",
        ]


class PartnerProgramMaterialSerializer(serializers.ModelSerializer):
    class Meta:
        model = PartnerProgramMaterial
        fields = ("title", "url")


class PartnerProgramFieldValueSerializer(serializers.ModelSerializer):
    field_name = serializers.CharField(source="field.name")
    value = serializers.SerializerMethodField()

    class Meta:
        model = PartnerProgramFieldValue
        fields = [
            "field_name",
            "value",
        ]

    def get_value(self, obj):
        return obj.get_value()


class PartnerProgramFieldSerializer(serializers.ModelSerializer):
    options = serializers.SerializerMethodField()

    class Meta:
        model = PartnerProgramField
        fields = [
            "id",
            "name",
            "label",
            "field_type",
            "is_required",
            "show_filter",
            "help_text",
            "options",
        ]

    def get_options(self, obj):
        return obj.get_options_list()


class ProgramProjectFilterRequestSerializer(serializers.Serializer):
    filters = serializers.DictField(
        child=serializers.ListField(child=serializers.CharField()),
        required=False,
        help_text="Словарь: ключ = PartnerProgramField.name, значение = список выбранных опций",
    )
    page = serializers.IntegerField(required=False, default=1, min_value=1)
    page_size = serializers.IntegerField(
        required=False, default=20, min_value=1, max_value=200
    )
    MAX_FILTERS = 3

    def validate_filters(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError(
                "Поле filters должно быть объектом (словарём ключ-значение)"
            )

        if len(value) > self.MAX_FILTERS:
            raise serializers.ValidationError(
                f"Можно передать не более {self.MAX_FILTERS} фильтров."
            )

        cleaned: dict = {}
        for key, raw_values in value.items():
            if not isinstance(key, str) or not key.strip():
                raise serializers.ValidationError(
                    f"Ключи фильтров должны быть непустыми строками. Некорректный ключ: {key}"
                )

            if isinstance(raw_values, list):
                normalized_values = [
                    str(item).strip() for item in raw_values if str(item).strip() != ""
                ]
            else:
                normalized_values = (
                    [str(raw_values).strip()] if str(raw_values).strip() != "" else []
                )

            if not normalized_values:
                continue

            cleaned[key.strip()] = normalized_values

        return cleaned


class ProgramProjectCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = [
            "name",
            "description",
            "region",
            "industry",
            "presentation_address",
            "image_address",
            "cover_image_address",
            "actuality",
            "problem",
            "target_audience",
            "implementation_deadline",
            "trl",
            "is_company",
        ]

    def validate(self, data):
        validate_project({**data, "draft": True})
        return data


class PartnerProgramProjectApplySerializer(serializers.Serializer):
    project = ProgramProjectCreateSerializer()
    program_field_values = PartnerProgramFieldValueUpdateSerializer(
        many=True, required=False
    )
