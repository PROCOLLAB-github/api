from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from core.serializers import SkillToObjectSerializer
from core.services import get_views_count
from core.utils import get_user_online_cache_key
from files.serializers import UserFileSerializer
from industries.models import Industry
from partner_programs.models import (
    PartnerProgram,
    PartnerProgramProject,
)
from partner_programs.services.project_fields import program_link_form
from projects.models import (
    Achievement,
    Collaborator,
    Company,
    Project,
    ProjectCompany,
    ProjectGoal,
    Resource,
)
from projects.validators import validate_project
from projects.access import has_project_level_read_access, program_role_project_links
from vacancy.serializers import ProjectVacancyListSerializer

User = get_user_model()


class EmptySerializer(serializers.Serializer):
    pass


class AchievementListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Achievement
        fields = [
            "id",
            "title",
            "status",
        ]
        ref_name = "Projects"


class ProjectAchievementListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Achievement
        fields = [
            "id",
            "title",
            "status",
            "project",
        ]


class CollaboratorSerializer(serializers.ModelSerializer):
    # specify so that there's a clear indication that it's the user's id and not collaborator's id
    user_id = serializers.IntegerField(source="user.id")
    first_name = serializers.CharField(source="user.first_name")
    last_name = serializers.CharField(source="user.last_name")
    avatar = serializers.CharField(source="user.avatar")
    skills = SkillToObjectSerializer(many=True, read_only=True, source="user.skills")

    class Meta:
        model = Collaborator
        fields = [
            "user_id",
            "first_name",
            "last_name",
            "role",
            "skills",
            "avatar",
        ]


class ProjectCollaboratorSerializer(serializers.ModelSerializer):
    collaborators = CollaboratorSerializer(source="collaborator_set", many=True)

    class Meta:
        model = Project
        fields = ["collaborators"]


class PartnerProgramProjectSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="partner_program.name", read_only=True)
    program_link_id = serializers.IntegerField(source="pk", read_only=True)
    program_id = serializers.IntegerField(source="partner_program.id", read_only=True)
    is_submitted = serializers.BooleanField(source="submitted", read_only=True)
    can_submit = serializers.SerializerMethodField()
    program_fields = serializers.SerializerMethodField()
    program_field_values = serializers.SerializerMethodField()
    sections = serializers.SerializerMethodField()

    class Meta:
        model = PartnerProgramProject
        fields = [
            "name",
            "program_link_id",
            "program_id",
            "is_submitted",
            "can_submit",
            "sections",
            "program_fields",
            "program_field_values",
        ]

    def get_can_submit(self, obj):
        return (
            obj.partner_program.is_competitive
            and not obj.submitted
            and obj.partner_program.is_project_submission_open()
        )

    def to_representation(self, instance):
        self.link_form = program_link_form(instance)
        return super().to_representation(instance)

    def get_sections(self, obj):
        return self.link_form["sections"]

    def get_program_fields(self, obj):
        return [
            {key: value for key, value in field.items() if key != "value"}
            for field in self.link_form["fields"]
        ]

    def get_program_field_values(self, obj):
        return [
            {"field_name": field["name"], "value": field["value"]}
            for field in self.link_form["fields"]
            if field["value"] is not None
        ]


class ResponsibleMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "first_name", "last_name", "avatar")


class ProjectGoalBulkListSerializer(serializers.ListSerializer):
    """Bulk_create при POST запросе со списком объектов на /projects/{project_pk}/goals/."""

    def create(self, validated_data):
        project = self.context["project"]
        objs = [ProjectGoal(project=project, **item) for item in validated_data]
        created = ProjectGoal.objects.bulk_create(objs)
        return created


class ProjectGoalSerializer(serializers.ModelSerializer):
    project_id = serializers.IntegerField(read_only=True)
    responsible = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    responsible_info = ResponsibleMiniSerializer(source="responsible", read_only=True)

    class Meta:
        model = ProjectGoal
        fields = [
            "id",
            "project_id",
            "title",
            "completion_date",
            "responsible",
            "responsible_info",
            "is_done",
        ]
        read_only_fields = ["id", "project_id", "responsible_info"]
        list_serializer_class = ProjectGoalBulkListSerializer


class CompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Company
        fields = ("id", "name", "inn")
        read_only_fields = ("id",)


class ProjectCompanySerializer(serializers.ModelSerializer):
    company = CompanySerializer()
    project_id = serializers.IntegerField(read_only=True)
    decision_maker = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = ProjectCompany
        fields = ("id", "project_id", "company", "contribution", "decision_maker")


class ResourceSerializer(serializers.ModelSerializer):
    project_id = serializers.IntegerField(read_only=True)
    project = serializers.PrimaryKeyRelatedField(
        queryset=Project.objects.all(),
        write_only=True,
        required=False,
    )

    class Meta:
        model = Resource
        fields = (
            "id",
            "project_id",
            "project",
            "type",
            "description",
            "partner_company",
        )
        read_only_fields = ("id", "project")

    def validate(self, attrs):
        project = attrs.get("project", getattr(self.instance, "project", None))
        partner_company = attrs.get(
            "partner_company", getattr(self.instance, "partner_company", None)
        )
        if project and partner_company:
            exists = ProjectCompany.objects.filter(
                project=project, company=partner_company
            ).exists()
            if not exists:
                raise serializers.ValidationError(
                    {
                        "partner_company": "Эта компания не является партнёром данного проекта."
                    }
                )
        return attrs

    def create(self, validated_data):
        obj = Resource(**validated_data)
        try:
            obj.full_clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict)
        obj.save()
        return obj

    def update(self, instance, validated_data):
        for key, value in validated_data.items():
            setattr(instance, key, value)
        try:
            instance.full_clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict)
        instance.save()
        return instance


class ProjectDetailSerializer(serializers.ModelSerializer):
    is_default_cover = serializers.SerializerMethodField()
    achievements = AchievementListSerializer(many=True, read_only=True)
    cover = UserFileSerializer(required=False)
    collaborators = CollaboratorSerializer(
        source="collaborator_set", many=True, read_only=True
    )
    vacancies = ProjectVacancyListSerializer(many=True, read_only=True)
    goals = ProjectGoalSerializer(many=True, read_only=True)
    partners = ProjectCompanySerializer(
        source="project_companies", many=True, read_only=True
    )
    resources = ResourceSerializer(many=True, read_only=True)
    short_description = serializers.SerializerMethodField()
    industry_id = serializers.IntegerField(required=False)
    views_count = serializers.SerializerMethodField(method_name="count_views")
    links = serializers.SerializerMethodField()
    partner_program = serializers.SerializerMethodField()
    partner_program_tags = serializers.SerializerMethodField()
    actuality = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    problem = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    target_audience = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    implementation_deadline = serializers.DateField(required=False, allow_null=True)
    trl = serializers.IntegerField(required=False, allow_null=True)

    def get_is_default_cover(self, project):
        """Сверяет URL с системными обложками, а не с владельцем или доменом.

        Набор живёт только в этом экземпляре сериализатора: один запрос даже
        при many=True, без глобального устаревающего кеша и N+1 на новый флаг.
        После PUT проверяется фактический URL, назначенный Project.save().
        """
        from projects.models import DefaultProjectCover

        if not hasattr(self, "_default_cover_urls"):
            self._default_cover_urls = set(
                DefaultProjectCover.objects.filter(image__isnull=False)
                .exclude(image_id="")
                .values_list("image_id", flat=True)
            )
        return project.cover_image_address in self._default_cover_urls

    def get_partner_program(self, project):
        user = getattr(self.context.get("request"), "user", None)
        link = self.context.get("program_link")
        if link is not None:
            return PartnerProgramProjectSerializer(link).data
        independent_access = has_project_level_read_access(user, project)
        if user and user.is_authenticated and not independent_access:
            link = (
                program_role_project_links(user, project)
                .select_related("partner_program")
                .order_by("pk")
                .first()
            )
            if link is None and (project.draft or not project.is_public):
                return None
        # Independent project roles and existing public readers retain the legacy
        # singular contract. Program-role readers serialize only an eligible link.
        if link is None:
            link = (
                project.program_links.select_related("partner_program")
                .order_by("pk")
                .first()
            )
        if link is None:
            return None
        data = PartnerProgramProjectSerializer(link).data
        link_count = project.program_links.count()
        if link_count > 1:
            data.pop("sections")
        if independent_access:
            data["program_link_count"] = link_count
        return data

    @classmethod
    def get_partner_program_tags(cls, project):
        profiles_qs = project.partner_program_profiles.select_related(
            "partner_program"
        ).only("partner_program__tag")
        return [profile.partner_program.tag for profile in profiles_qs]

    @classmethod
    def get_links(cls, project):
        return [link.link for link in project.links.all()]

    def validate(self, data):
        super().validate(data)
        return validate_project(data)

    @classmethod
    def get_short_description(cls, project):
        return project.get_short_description()

    def count_views(self, project):
        return get_views_count(project)

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)
        instance.save()
        return instance

    class Meta:
        model = Project
        fields = [
            "id",
            "name",
            "description",
            "short_description",
            "achievements",
            "goals",
            "links",
            "region",
            "industry",
            "industry_id",
            "presentation_address",
            "image_address",
            "collaborators",
            "partners",
            "leader",
            "draft",
            "is_company",
            "vacancies",
            "resources",
            "datetime_created",
            "datetime_updated",
            "views_count",
            "is_public",
            "cover",
            "cover_image_address",
            "is_default_cover",
            "actuality",
            "problem",
            "target_audience",
            "implementation_deadline",
            "trl",
            "partner_program_tags",
            "partner_program",
        ]
        read_only_fields = [
            "leader",
            "views_count",
            "datetime_created",
            "datetime_updated",
            "is_company",
            "is_public",
        ]


class ProjectListSerializer(serializers.ModelSerializer):
    views_count = serializers.SerializerMethodField(method_name="count_views")
    short_description = serializers.SerializerMethodField()
    partner_program = serializers.SerializerMethodField()

    @classmethod
    def count_views(cls, project):
        return get_views_count(project)

    @classmethod
    def get_short_description(cls, project):
        return project.get_short_description()

    @staticmethod
    def _get_program_link(project):
        links_cache = getattr(project, "_prefetched_objects_cache", {}).get(
            "program_links"
        )
        if links_cache:
            return links_cache[0]
        return project.program_links.select_related("partner_program").first()

    @classmethod
    def get_partner_program(cls, project):
        link = cls._get_program_link(project)
        if link and link.partner_program:
            return {
                "id": link.partner_program_id,
                "name": link.partner_program.name,
            }
        return None

    class Meta:
        model = Project
        fields = [
            "id",
            "name",
            "leader",
            "short_description",
            "image_address",
            "industry",
            "draft",
            "views_count",
            "is_company",
            "partner_program",
        ]

        read_only_fields = [
            "leader",
            "views_count",
            "is_company",
            "partner_program",
        ]

    def is_valid(self, *, raise_exception=False):
        return super().is_valid(raise_exception=raise_exception)

    def validate(self, data):
        super().validate(data)
        return validate_project(data)


class ProjectIndustrySerializer(serializers.ModelSerializer):
    id = serializers.IntegerField()
    name = serializers.CharField(read_only=True)

    class Meta:
        model = Industry
        fields = [
            "id",
            "name",
        ]


class AchievementDetailSerializer(serializers.ModelSerializer):
    projects = ProjectListSerializer(many=True, read_only=True)

    class Meta:
        model = Achievement
        fields = [
            "id",
            "title",
            "status",
            "projects",
        ]
        ref_name = "Projects"


class ProjectSubscribersListSerializer(serializers.ModelSerializer):
    is_online = serializers.SerializerMethodField()

    def get_is_online(self, user: User) -> bool:
        request = self.context.get("request")
        if request and request.user.is_authenticated and request.user.id == user.id:
            return True

        cache_key = get_user_online_cache_key(user)
        is_online = cache.get(cache_key, False)
        return is_online

    class Meta:
        model = User
        fields = [
            "id",
            "first_name",
            "last_name",
            "avatar",
            "is_online",
        ]


class ProjectDuplicateRequestSerializer(serializers.Serializer):
    project_id = serializers.IntegerField()
    partner_program_id = serializers.IntegerField()

    def validate(self, data):
        project_id = data["project_id"]
        partner_program_id = data["partner_program_id"]
        request = self.context["request"]

        try:
            project = Project.objects.get(pk=project_id)
        except Project.DoesNotExist:
            raise serializers.ValidationError("Проект с указанным ID не найден.")

        if project.leader != request.user:
            raise serializers.ValidationError(
                {"error": "Только лидер проекта может дублировать его в программу."}
            )

        try:
            partner_program = PartnerProgram.objects.get(pk=partner_program_id)
        except PartnerProgram.DoesNotExist:
            raise serializers.ValidationError(
                "Партнёрская программа с указанным ID не найдена."
            )

        exists = PartnerProgramProject.objects.filter(
            project__name=project.name, partner_program=partner_program
        ).exists()

        if exists:
            raise serializers.ValidationError(
                f"Проект с именем '{project.name}' уже привязан к партнёрской программе '{partner_program.name}'."
            )

        return data


class ProjectCompanyUpsertSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255)
    inn = serializers.RegexField(regex=r"^\d{10}(\d{2})?$")

    contribution = serializers.CharField(allow_blank=True, required=False, default="")
    decision_maker = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), allow_null=True, required=False, default=None
    )

    def validate(self, attrs):
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        project = self.context["project"]
        name = validated_data["name"].strip()
        inn = validated_data["inn"]
        contribution = validated_data.get("contribution", "")
        decision_maker = validated_data.get("decision_maker", None)

        company, _ = Company.objects.get_or_create(
            inn=inn,
            defaults={"name": name},
        )

        link, created = ProjectCompany.objects.get_or_create(
            project=project,
            company=company,
            defaults={"contribution": contribution, "decision_maker": decision_maker},
        )
        if not created:
            updated = False
            if "contribution" in self.initial_data:
                link.contribution = contribution
                updated = True
            if "decision_maker" in self.initial_data:
                link.decision_maker = decision_maker
                updated = True
            if updated:
                link.save()

        return link

    def to_representation(self, instance: ProjectCompany):
        return ProjectCompanySerializer(instance).data


class ProjectCompanyUpdateSerializer(serializers.ModelSerializer):
    contribution = serializers.CharField(allow_blank=True, required=False)
    decision_maker = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), allow_null=True, required=False
    )

    class Meta:
        model = ProjectCompany
        fields = ("contribution", "decision_maker")
