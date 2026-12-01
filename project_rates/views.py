from django.utils import timezone
from rest_framework import generics, serializers, status
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.response import Response

from django_filters import rest_framework as filters

from projects.filters import ProjectFilter
from project_rates.criteria_policy import revision
from project_rates.pagination import RateProjectsPagination
from project_rates.serializers import (
    ProjectScoreCreateSerializer,
    ProjectListForRateSerializer,
)
from project_rates.services import (
    EvaluationDeadlinePassed,
    MaxProjectRatesReached,
    extract_project_rate_filters,
    get_projects_for_rate_queryset,
    get_rate_program,
    submit_project_scores,
)
from users.models import Expert
from users.permissions import IsExpert, IsExpertPost


class CanReadProjectRatings(IsExpert):
    def has_permission(self, request, view):
        if (
            request.user.is_authenticated
            and request.user.is_active
            and Expert.objects.filter(
                user=request.user, programs__pk=view.kwargs.get("program_id")
            ).exists()
        ):
            return True
        return super().has_permission(request, view)


class CanSubmitProjectRating(IsExpertPost):
    def has_permission(self, request, view):
        if (
            request.user.is_authenticated
            and request.user.is_active
            and Expert.objects.filter(user=request.user, programs__isnull=False).exists()
        ):
            return True
        return super().has_permission(request, view)


class RateProject(generics.CreateAPIView):
    serializer_class = ProjectScoreCreateSerializer
    permission_classes = [CanSubmitProjectRating]

    def create(self, request, *args, **kwargs) -> Response:
        try:
            submit_project_scores(
                user=request.user,
                project_id=self.kwargs.get("project_id"),
                data=request.data,
            )
            return Response({"success": True}, status=status.HTTP_201_CREATED)
        except Expert.DoesNotExist:
            return Response(
                {"error": "you have no permission to rate this program"},
                status=status.HTTP_403_FORBIDDEN,
            )
        except EvaluationDeadlinePassed as e:
            return Response(
                {"error": e.code, "detail": e.detail},
                status=status.HTTP_409_CONFLICT,
            )
        except MaxProjectRatesReached as e:
            return Response(
                {
                    "error": str(e),
                    "max_project_rates": e.max_project_rates,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        except PermissionDenied as error:
            return Response({"detail": error.detail}, status=error.status_code)
        except APIException as error:
            if isinstance(request.data, dict):
                return Response(error.detail, status=error.status_code)
            return Response({"error": str(error)}, status=error.status_code)
        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class ProjectListForRate(generics.ListAPIView):
    permission_classes = [CanReadProjectRatings]
    serializer_class = ProjectListForRateSerializer
    filter_backends = [filters.DjangoFilterBackend]
    filterset_class = ProjectFilter
    pagination_class = RateProjectsPagination

    def post(self, request, *args, **kwargs):
        """Allow POST with filters in JSON body."""
        return self.list(request, *args, **kwargs)

    def _get_program(self):
        if not hasattr(self, "_program"):
            self._program = get_rate_program(self.kwargs.get("program_id"))
        return self._program

    def get_queryset(self):
        assigned_only = self.request.query_params.get("assigned_only") == "1"
        queryset = get_projects_for_rate_queryset(
            program=self._get_program(),
            user=self.request.user,
            field_filters=extract_project_rate_filters(
                self.request.method,
                getattr(self.request, "data", None),
            ),
            assigned_only=assigned_only,
        )
        if assigned_only and "project_id" in self.request.query_params:
            project_id = serializers.IntegerField(min_value=1).run_validation(
                self.request.query_params["project_id"]
            )
            queryset = queryset.filter(pk=project_id)
        return queryset

    def get_serializer_context(self):
        context = super().get_serializer_context()
        program = self._get_program()
        context["program_max_rates"] = program.max_project_rates
        if self.request.query_params.get("assigned_only") == "1":
            context.update(
                assigned_program=program,
                criteria_revision=revision(program),
                program_criteria=list(program.criterias.order_by("pk")),
                include_program_fields="project_id" in self.request.query_params,
                now=timezone.now(),
            )
        return context

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if request.query_params.get("assigned_only") == "1":
            response["Cache-Control"] = "private, no-store"
        return response
