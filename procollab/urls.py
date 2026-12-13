from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, re_path

from partner_programs.solution_form_api import SolutionFormTemplatesView
from drf_yasg import openapi
from drf_yasg.views import get_schema_view
from rest_framework import authentication, permissions
from rest_framework_simplejwt.views import (
    TokenRefreshView,
    TokenVerifyView,
)
from partner_programs.submission_assignment_views import (
    SubmissionAssignmentRevokeView,
)
from users.authentication import ActivityTrackingJWTAuthentication
from users.token_views import ThrottledTokenObtainPairView

schema_view = get_schema_view(
    openapi.Info(
        title="ProCollab API",
        default_version="v1",
        description="API for ProCollab",
    ),
    public=False,
    authentication_classes=[
        authentication.SessionAuthentication,
        authentication.BasicAuthentication,
        ActivityTrackingJWTAuthentication,
    ],
    permission_classes=[permissions.IsAdminUser],
)

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api-auth/", include("rest_framework.urls")),
    re_path(
        r"^swagger(?P<format>\.json|\.yaml)$",
        schema_view.without_ui(cache_timeout=0),
        name="schema-json",
    ),
    re_path(
        r"^swagger/$",
        schema_view.with_ui("swagger", cache_timeout=0),
        name="schema-swagger-ui",
    ),
    re_path(
        r"^redoc/$", schema_view.with_ui("redoc", cache_timeout=0), name="schema-redoc"
    ),
    path("files/", include("files.urls", namespace="files")),
    path("industries/", include("industries.urls", namespace="industries")),
    path("projects/", include("projects.urls", namespace="projects")),
    path("vacancies/", include("vacancy.urls", namespace="vacancies")),
    path("core/", include("core.urls", namespace="core")),
    path("invites/", include("invites.urls", namespace="invites")),
    path("auth/", include(("users.urls", "users"), namespace="users")),
    path("chats/", include("chats.urls", namespace="chats")),
    # Модуль мероприятий сейчас отложен, поэтому публичные /events/ endpoints
    # отключены. Для возврата модуля раскомментировать строку ниже.
    # path("events/", include("events.urls", namespace="events")),
    path("programs/", include("partner_programs.urls", namespace="partner_programs")),
    path("solution-invitations/", include("partner_programs.solution_invitation_urls")),
    path("solution-form-templates/", SolutionFormTemplatesView.as_view()),
    path("courses/", include("courses.urls", namespace="courses")),
    path("rate-project/", include(("project_rates.urls", "rate_projects"))),
    path("evaluation/", include("project_rates.workspace_urls")),
    path("feed/", include("feed.urls", namespace="feed")),
    path(
        "notifications/",
        include("notifications.urls", namespace="notifications"),
    ),
    path(
        "api/token/",
        ThrottledTokenObtainPairView.as_view(),
        name="token_obtain_pair",
    ),
    path("api/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("api/token/verify/", TokenVerifyView.as_view(), name="token_verify"),
    path("", include("metrics.urls", namespace="metrics")),
    path("anymail/", include("anymail.urls")),
]

if settings.NEXTGEN_SURFACE_ENABLED:
    urlpatterns += [
        path(
            "applications/",
            include("partner_programs.application_urls", namespace="applications"),
        ),
        path(
            "submissions/",
            include("partner_programs.submission_urls", namespace="submissions"),
        ),
        path(
            "evaluations/",
            include("partner_programs.evaluation_urls", namespace="evaluations"),
        ),
        path(
            "expert/",
            include("partner_programs.expert_urls", namespace="expert_submissions"),
        ),
        path(
            "submission-assignments/<int:assignment_id>/revoke/",
            SubmissionAssignmentRevokeView.as_view(),
            name="submission-assignment-revoke",
        ),
        path(
            "team-invites/",
            include("partner_programs.team_invite_urls", namespace="team_invites"),
        ),
    ]

if settings.DEBUG:
    import debug_toolbar

    urlpatterns += [path("__debug__/", include(debug_toolbar.urls))]
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
