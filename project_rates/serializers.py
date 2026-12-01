from rest_framework import serializers

from core.services import get_views_count
from partner_programs.models import PartnerProgramProject
from partner_programs.services.project_fields import program_link_fields
from projects.models import Collaborator, Project
from .evaluation_math import complete_values
from .models import Criteria, ProjectScore
from .project_scoring import project_scoring_blocker
from .typing import CriteriasResponse, ProjectScoresResponse
from .validators import ProjectScoreValidator


class ProjectScoreCreateSerializer(serializers.ModelSerializer):
    def __init__(self, *args, **kwargs):
        self.criteria_to_get = kwargs.pop("criteria_to_get", None)
        super(ProjectScoreCreateSerializer, self).__init__(*args, **kwargs)

    class Meta:
        model = ProjectScore
        fields = ["criteria", "user", "project", "value"]
        validators = []

    def get_queryset(self):
        return self.Meta.model.objects.filter(
            criteria__id__in=self.criteria_to_get
        ).select_related("criteria", "project", "user")

    def validate(self, data):
        criteria = data["criteria"]
        data_to_validate = {
            "criteria_type": criteria.type,
            "value": data.get("value"),
            "criteria_min_value": criteria.min_value,
            "criteria_max_value": criteria.max_value,
        }
        ProjectScoreValidator.validate(**data_to_validate)
        return data


class CriteriaSerializer(serializers.ModelSerializer):
    class Meta:
        model = Criteria
        exclude = ["partner_program"]


class ProjectScoreSerializer(serializers.ModelSerializer):
    criteria = CriteriaSerializer()
    expert_id = serializers.IntegerField(source="user_id", read_only=True)

    class Meta:
        model = ProjectScore
        fields = [
            "criteria",
            "expert_id",
            "value",
        ]

    def to_representation(self, instance):
        """For a 'flat' structure without nesting."""
        representation = super().to_representation(instance)
        criteria_data = representation.pop("criteria")
        return {**criteria_data, **representation}


class ProjectListForRateSerializer(serializers.ModelSerializer):
    views_count = serializers.SerializerMethodField()
    criterias = serializers.SerializerMethodField()
    scored = serializers.SerializerMethodField()
    rated_experts = serializers.SerializerMethodField()
    rated_count = serializers.SerializerMethodField()
    max_rates = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = [
            "id",
            "name",
            "leader",
            "description",
            "image_address",
            "presentation_address",
            "industry",
            "region",
            "views_count",
            "scored",
            "rated_experts",
            "rated_count",
            "max_rates",
            "criterias",
        ]

    def get_views_count(self, obj) -> int:
        return get_views_count(obj)

    def _get_program_scores(self, obj):
        if hasattr(obj, "_program_scores"):
            return obj._program_scores
        program_id = self.context["view"].kwargs.get("program_id")
        return ProjectScore.objects.filter(
            project=obj, criteria__partner_program_id=program_id
        ).select_related("criteria", "user")

    def _get_user_scores(self, obj):
        scores = self._get_program_scores(obj)
        request = self.context.get("request")
        if request and getattr(request.user, "is_authenticated", False):
            return [score for score in scores if score.user_id == request.user.id]
        return []

    def get_criterias(self, obj) -> CriteriasResponse | ProjectScoresResponse:
        user_scores = self._get_user_scores(obj)
        if "assigned_program" in self.context:
            scores = {score.criteria_id: score for score in user_scores}
            return [
                {
                    **CriteriaSerializer(criterion).data,
                    **(
                        dict(
                            value=scores[criterion.pk].value,
                            expert_id=scores[criterion.pk].user_id,
                        )
                        if criterion.pk in scores
                        else {}
                    ),
                }
                for criterion in self.context["program_criteria"]
            ]
        if user_scores:
            serializer = ProjectScoreSerializer(user_scores, many=True)
            return serializer.data
        program_id = self.context["view"].kwargs.get("program_id")
        criterias = Criteria.objects.filter(partner_program__id=program_id)
        serializer = CriteriaSerializer(criterias, many=True)
        return serializer.data

    def get_scored(self, obj) -> bool:
        user_scores = self._get_user_scores(obj)
        if "assigned_program" in self.context:
            return complete_values(
                self.context["program_criteria"],
                {score.criteria_id: score.value for score in user_scores},
            )
        return bool(user_scores)

    def get_rated_experts(self, obj) -> list[int]:
        program_scores = self._get_program_scores(obj)
        return list({score.user_id for score in program_scores})

    def get_rated_count(self, obj) -> int:
        rated_attr = getattr(obj, "rated_count", None)
        if rated_attr is not None:
            return rated_attr
        program_scores = self._get_program_scores(obj)
        return len({score.user_id for score in program_scores})

    def get_max_rates(self, obj):
        return self.context.get("program_max_rates")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        program = self.context.get("assigned_program")
        if program is None:
            return data

        user = self.context["request"].user
        link = (
            PartnerProgramProject.objects.filter(
                partner_program=program, project=instance
            )
            .order_by("pk")
            .first()
        )
        reason = project_scoring_blocker(
            program,
            now=self.context["now"],
            has_criteria=bool(self.context["program_criteria"]),
            submitted=bool(link and link.submitted),
            own_team=instance.leader_id == user.pk
            or Collaborator.objects.filter(project=instance, user_id=user.pk).exists(),
            rated_count=self.get_rated_count(instance),
            has_own_scores=bool(self._get_user_scores(instance)),
        )
        data.update(
            criteria_revision=self.context["criteria_revision"],
            managed_evaluation=True,
            program_link_id=link.pk if link else None,
            can_rate=link is not None and reason is None,
            blocked_reason=reason if link else "Проект не привязан к этой программе.",
        )
        if link and self.context["include_program_fields"]:
            data["program_fields"] = program_link_fields(link.pk, user)["fields"]
        return data
