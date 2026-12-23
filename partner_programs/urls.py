# Roadmap: DEV-076, DEV-056

from django.conf import settings
from django.urls import path

from partner_programs.project_compat import ProjectContextView

from news.views import NewsDetail, NewsDetailSetLiked, NewsDetailSetViewed, NewsList
from partner_programs.applications_views import (
    MyProgramApplicationView,
    ProgramApplicationCreateView,
)
from partner_programs.certificate_views import (
    CertificateSettingsView,
    CertificateAssetView,
    CertificatePreviewView,
    CertificateTestView,
    CertificateActivateView,
    CertificateQueueView,
    CertificateJournalView,
    CertificateRetryView,
    CertificateSelectionView,
    CertificateDownloadView,
    CertificateArchiveView,
    MyCertificatesView,
    PublicCertificateDownloadView,
)
from partner_programs.evaluation_views import (
    ProgramEvaluationDetailView,
    ProgramEvaluationListView,
)
from partner_programs.launch_visibility import program_view
from partner_programs.registration_connection_views import RegistrationConnectionView
from partner_programs.registration_views import (
    PublicRegistrationActionView,
    PublicRegistrationView,
    RegistrationImportView,
    RegistrationPublishView,
    RegistrationSettingsView,
)
from partner_programs.organizer_views import (
    OrganizerAccessView,
    OrganizerInvitationActionView,
    OrganizersView,
    PublicOrganizerInvitationActionView,
    PublicOrganizerInvitationView,
)
from partner_programs.program_guide_views import ManagementHelpStateView
from partner_programs.program_material_views import ProgramMaterialsView, ProgramMaterialView
from partner_programs.project_bulk_api import (
    ProjectBulkApplyView,
    ProjectBulkExpertsView,
    ProjectBulkPreviewView,
    ProjectBulkSelectionView,
)
from partner_programs.project_evaluation_detail_views import ProgramProjectEvaluationDetailView
from partner_programs.project_team_views import ProgramProjectTeamView
from partner_programs.published_projects_api import PublishedProgramProjectsView
from partner_programs.project_case_views import (
    ProgramProjectCaseApplyView,
    ProgramProjectCasePreviewView,
    ProgramProjectCaseView,
)
from partner_programs.project_detach_views import (
    ProgramProjectDetachApplyView,
    ProgramProjectDetachPreviewView,
)
from partner_programs.project_manual_submission_views import (
    ProgramProjectSubmissionApplyView,
    ProgramProjectSubmissionPreviewView,
)
from partner_programs.project_form_views import ManagementProjectFormView
from partner_programs.project_field_views import (
    ManagementProjectFieldsView,
    ManagementProjectFieldView,
)
from partner_programs.program_launch_views import (
    ManagedLaunchProgramsView,
    ManagementCasesView,
    ManagementOverviewView,
    ManagementSettingsView,
    ProgramCapabilitiesView,
    ProgramDraftCreateView,
    ProgramPreviewView,
    ProgramPublishView,
    ProgramReadinessView,
    ProgramReturnToDraftView,
)
from partner_programs.manager_overview_views import (
    ManagedProgramListView,
    ManagerProgramOverviewView,
)
from partner_programs.participant_export_views import (
    ParticipantExportDownloadView,
    ParticipantExportJobsView,
    ParticipantExportJobView,
)
from partner_programs.participant_registration_views import (
    ProgramParticipantAnswersView,
    ProgramParticipantListView,
)
from partner_programs.participant_removal_views import (
    ProgramParticipantRemovalApplyView,
    ProgramParticipantRemovalPreviewView,
)
from partner_programs.project_analytics_views import (
    ProjectAnalyticsAPIView,
    ProjectAnalyticsAssignmentsAPIView,
    ProjectAnalyticsAssignmentScoresAPIView,
    ProjectAnalyticsParticipantsWithoutTeamAPIView,
    ProjectAnalyticsParticipantsWithoutVisitAPIView,
    ProjectAnalyticsProjectsAwaitingEvaluationAPIView,
    ProjectAnalyticsProjectsNotSubmittedAPIView,
)
from partner_programs.program_evaluation_views import (
    ManagementCriteriaView,
    ManagementResultsExportView,
    ManagementResultsView,
)
from partner_programs.submission_assignment_views import (
    ProgramSubmissionAssignmentListCreateView,
)
from partner_programs.views import (
    PartnerProgramCreateUserAndRegister,
    PartnerProgramDataSchema,
    PartnerProgramDetail,
    PartnerProgramExportProjectsAPIView,
    PartnerProgramExportRatesAPIView,
    PartnerProgramList,
    PartnerProgramProjectApplyView,
    PartnerProgramProjectsAPIView,
    PartnerProgramProjectSubmitView,
    PartnerProgramProjectFieldsView,
    PartnerProgramRegister,
    PartnerProgramSetLiked,
    PartnerProgramSetViewed,
    PartnerProgramWelcomeAcknowledgement,
    ProgramFiltersAPIView,
    ProgramProjectFilterAPIView,
)

from partner_programs.widget_views import ProgramRoleWidgetAPIView

from partner_programs.attention_views import AttentionActionView
from partner_programs.report_views import ProgramReportView
from project_rates.workspace_views import (
    AllocationApplyView,
    AllocationView,
    EvaluatorsView,
    ExpertCaseScopeView,
    ExpertsBulkView,
    ExpertsExportView,
    ExpertsView,
    InvitationActionView,
    ProjectExpertsView,
)

app_name = "partner_programs"

urlpatterns = [
    path("<int:pk>/solution-context/", ProjectContextView.as_view()),
    path("capabilities/", ProgramCapabilitiesView.as_view()),
    path(
        "<int:pk>/published-projects/",
        PublishedProgramProjectsView.as_view(),
        name="published-projects",
    ),
    path("drafts/", ProgramDraftCreateView.as_view()),
    path("managed-launch/", ManagedLaunchProgramsView.as_view()),
    path("<int:pk>/management/", ManagementOverviewView.as_view()),
    path("<int:pk>/management/help-state/", ManagementHelpStateView.as_view(), name="management-help-state"),
    path("<int:pk>/management/registration/", RegistrationSettingsView.as_view()),
    path(
        "<int:pk>/management/registration/connection/",
        RegistrationConnectionView.as_view(),
        name="management-registration-connection",
    ),
    path("<int:pk>/management/registration/publish/", RegistrationPublishView.as_view()),
    path("<int:pk>/management/registration/import/", RegistrationImportView.as_view()),
    path("<int:pk>/registration/", PublicRegistrationView.as_view()),
    path("<int:pk>/registration/<str:action>/", PublicRegistrationActionView.as_view()),
    path(
        "organizer-invitations/<str:token>/",
        PublicOrganizerInvitationView.as_view(),
    ),
    path(
        "organizer-invitations/<str:token>/<str:action>/",
        PublicOrganizerInvitationActionView.as_view(),
    ),
    path(
        "<int:pk>/management/organizers/",
        OrganizersView.as_view(),
    ),
    path(
        "<int:pk>/management/organizers/<int:user_id>/remove/",
        OrganizerAccessView.as_view(),
    ),
    path(
        "<int:pk>/management/organizer-invitations/<int:invitation_id>/<str:action>/",
        OrganizerInvitationActionView.as_view(),
    ),
    path("<int:pk>/management/materials/", ProgramMaterialsView.as_view(), name="management-materials"),
    path(
        "<int:pk>/management/materials/<int:material_id>/",
        ProgramMaterialView.as_view(),
        name="management-material",
    ),
    path("<int:pk>/management/settings/cases/", ManagementCasesView.as_view()),
    path(
        "<int:pk>/management/project-form/",
        ManagementProjectFormView.as_view(),
        name="management-project-form",
    ),
    path(
        "<int:pk>/management/projects/selection/",
        ProjectBulkSelectionView.as_view(),
        name="management-project-bulk-selection",
    ),
    path(
        "<int:pk>/management/projects/bulk/preview/",
        ProjectBulkPreviewView.as_view(),
        name="management-project-bulk-preview",
    ),
    path(
        "<int:pk>/management/projects/bulk/apply/",
        ProjectBulkApplyView.as_view(),
        name="management-project-bulk-apply",
    ),
    path(
        "<int:pk>/management/projects/bulk/experts/",
        ProjectBulkExpertsView.as_view(),
        name="management-project-bulk-experts",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/detach/preview/",
        ProgramProjectDetachPreviewView.as_view(),
        name="management-project-detach-preview",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/detach/apply/",
        ProgramProjectDetachApplyView.as_view(),
        name="management-project-detach-apply",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/submit/preview/",
        ProgramProjectSubmissionPreviewView.as_view(),
        name="management-project-submit-preview",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/submit/apply/",
        ProgramProjectSubmissionApplyView.as_view(),
        name="management-project-submit-apply",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/team/",
        ProgramProjectTeamView.as_view(),
        name="management-project-team",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/evaluation/",
        ProgramProjectEvaluationDetailView.as_view(),
        name="management-project-evaluation",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/case/",
        ProgramProjectCaseView.as_view(),
        name="management-project-case",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/case/preview/",
        ProgramProjectCasePreviewView.as_view(),
        name="management-project-case-preview",
    ),
    path(
        "<int:pk>/management/projects/<int:link_id>/case/apply/",
        ProgramProjectCaseApplyView.as_view(),
        name="management-project-case-apply",
    ),
    path(
        "<int:pk>/management/settings/project-fields/",
        ManagementProjectFieldsView.as_view(),
        name="management-project-fields",
    ),
    path(
        "<int:pk>/management/settings/project-fields/<int:field_id>/",
        ManagementProjectFieldView.as_view(),
        name="management-project-field",
    ),
    path("<int:pk>/management/settings/<str:section>/", ManagementSettingsView.as_view()),
    path("<int:pk>/management/launch/", ProgramReadinessView.as_view()),
    path("<int:pk>/management/preview/", ProgramPreviewView.as_view()),
    path("<int:pk>/management/publish/", ProgramPublishView.as_view()),
    path("<int:pk>/management/return-to-draft/", ProgramReturnToDraftView.as_view()),
    path(
        "<int:pk>/management/certificates/",
        CertificateSettingsView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/assets/",
        CertificateAssetView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/assets/<int:asset_id>/",
        CertificateAssetView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/preview/",
        CertificatePreviewView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/test/",
        CertificateTestView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/activate/",
        CertificateActivateView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/queue/<str:action>/",
        CertificateQueueView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/deliveries/",
        CertificateJournalView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/retry/",
        CertificateRetryView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/selection/",
        CertificateSelectionView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/deliveries/<uuid:certificate_id>/pdf/",
        CertificateDownloadView.as_view(),
    ),
    path(
        "<int:pk>/management/certificates/archive/",
        CertificateArchiveView.as_view(),
    ),
    path(
        "<int:pk>/certificates/me/",
        MyCertificatesView.as_view(),
    ),
    path(
        "<int:pk>/certificates/download/<uuid:token>/",
        PublicCertificateDownloadView.as_view(),
    ),
    path(
        "<int:pk>/project-analytics/export/",
        ProgramReportView.as_view(),
        name="project-analytics-export",
    ),
    path(
        "<int:pk>/project-analytics/attention/<str:category>/<str:action>/",
        AttentionActionView.as_view(),
        name="project-analytics-attention-action",
    ),
    path(
        "<int:pk>/analytics-widget/",
        ProgramRoleWidgetAPIView.as_view(),
        name="analytics-widget",
    ),
    path("", PartnerProgramList.as_view()),
    path(
        "<int:pk>/management/criteria/",
        ManagementCriteriaView.as_view(),
        name="management-criteria",
    ),
    path(
        "<int:pk>/management/experts/", ExpertsView.as_view(), name="management-experts"
    ),
    path(
        "<int:pk>/management/experts/export/",
        ExpertsExportView.as_view(),
        name="management-experts-export",
    ),
    path(
        "<int:pk>/management/experts/bulk/",
        ExpertsBulkView.as_view(),
        name="management-experts-bulk",
    ),
    path(
        "<int:pk>/management/experts/<int:expert_id>/cases/",
        ExpertCaseScopeView.as_view(),
        name="management-expert-case-scope",
    ),
    path(
        "<int:pk>/management/expert-invitations/<int:invitation_id>/<str:action>/",
        InvitationActionView.as_view(),
        name="management-expert-invitation-action",
    ),
    path(
        "<int:pk>/management/project-experts/",
        ProjectExpertsView.as_view(),
        name="management-project-experts",
    ),
    path(
        "<int:pk>/management/expert-allocation/",
        AllocationView.as_view(),
        name="management-expert-allocation",
    ),
    path(
        "<int:pk>/management/expert-allocation/apply/",
        AllocationApplyView.as_view(),
        name="management-expert-allocation-apply",
    ),
    path(
        "<int:pk>/management/evaluators/",
        EvaluatorsView.as_view(),
        name="management-evaluators",
    ),
    path(
        "<int:pk>/management/results/",
        ManagementResultsView.as_view(),
        name="management-results",
    ),
    path(
        "<int:pk>/management/results/export/",
        ManagementResultsExportView.as_view(),
        name="management-results-export",
    ),
    path(
        "<int:program_id>/management/participants/",
        ProgramParticipantListView.as_view(),
        name="management-participants",
    ),
    path(
        "<int:program_id>/management/participants/selection/",
        ProgramParticipantListView.as_view(selection_only=True),
        name="management-participant-selection",
    ),
    path(
        "<int:program_id>/management/participants/removal/preview/",
        ProgramParticipantRemovalPreviewView.as_view(),
        name="management-participant-removal-preview",
    ),
    path(
        "<int:program_id>/management/participants/removal/apply/",
        ProgramParticipantRemovalApplyView.as_view(),
        name="management-participant-removal-apply",
    ),
    path(
        "<int:program_id>/management/participants/export-jobs/",
        ParticipantExportJobsView.as_view(),
        name="participant-export-jobs",
    ),
    path(
        "<int:program_id>/management/participants/export-selection-jobs/",
        ParticipantExportJobsView.as_view(selection_required=True),
        name="participant-export-selection-jobs",
    ),
    path(
        "<int:program_id>/management/participants/export-jobs/<uuid:job_id>/",
        ParticipantExportJobView.as_view(),
        name="participant-export-job",
    ),
    path(
        "<int:program_id>/management/participants/export-jobs/<uuid:job_id>/download/",
        ParticipantExportDownloadView.as_view(),
        name="participant-export-download",
    ),
    path(
        "<int:program_id>/management/participants/<int:registration_id>/answers/",
        ProgramParticipantAnswersView.as_view(),
        name="management-participant-answers",
    ),
    path(
        "<int:program_id>/project-analytics/",
        ProjectAnalyticsAPIView.as_view(),
        name="project-analytics",
    ),
    path(
        "<int:program_id>/project-analytics/assignments/",
        ProjectAnalyticsAssignmentsAPIView.as_view(),
        name="project-analytics-assignments",
    ),
    path(
        "<int:program_id>/project-analytics/assignments/<int:assignment_id>/scores/",
        ProjectAnalyticsAssignmentScoresAPIView.as_view(),
        name="project-analytics-assignment-scores",
    ),
    path(
        "<int:program_id>/project-analytics/participants-without-visit/",
        ProjectAnalyticsParticipantsWithoutVisitAPIView.as_view(),
        name="project-analytics-participants-without-visit",
    ),
    path(
        "<int:program_id>/project-analytics/participants-without-team/",
        ProjectAnalyticsParticipantsWithoutTeamAPIView.as_view(),
        name="project-analytics-participants-without-team",
    ),
    path(
        "<int:program_id>/project-analytics/projects-awaiting-evaluation/",
        ProjectAnalyticsProjectsAwaitingEvaluationAPIView.as_view(),
        name="project-analytics-projects-awaiting-evaluation",
    ),
    path(
        "<int:program_id>/project-analytics/projects-not-submitted/",
        ProjectAnalyticsProjectsNotSubmittedAPIView.as_view(),
        name="project-analytics-projects-not-submitted",
    ),
    path("<int:pk>/", program_view(PartnerProgramDetail)),
    path(
        "<int:pk>/acknowledge-welcome/",
        program_view(PartnerProgramWelcomeAcknowledgement),
        name="partner-program-acknowledge-welcome",
    ),
    path(
        "partner-program-projects/<int:pk>/submit/",
        program_view(PartnerProgramProjectSubmitView, project_link=True),
        name="partner-program-project-submit",
    ),
    path(
        "partner-program-projects/<int:pk>/submit-saved/",
        program_view(PartnerProgramProjectSubmitView, project_link=True),
        {"saved_project": True},
        name="partner-program-project-submit-saved",
    ),
    path(
        "partner-program-projects/<int:pk>/fields/",
        program_view(PartnerProgramProjectFieldsView, project_link=True),
        name="partner-program-project-fields",
    ),
    path("<int:pk>/schema/", program_view(PartnerProgramDataSchema)),
    path("<int:pk>/register/", program_view(PartnerProgramRegister)),
    path("<int:pk>/register_new/", program_view(PartnerProgramCreateUserAndRegister)),
    path("<int:pk>/set_liked/", program_view(PartnerProgramSetLiked)),
    path("<int:pk>/set_viewed/", program_view(PartnerProgramSetViewed)),
    path(
        "<int:partnerprogram_pk>/news/",
        program_view(NewsList, program_kwarg="partnerprogram_pk", allow_news=True),
    ),
    path(
        "<int:partnerprogram_pk>/news/<int:pk>/",
        program_view(NewsDetail, program_kwarg="partnerprogram_pk", allow_news=True),
    ),
    path(
        "<int:partnerprogram_pk>/news/<int:pk>/set_viewed/",
        program_view(NewsDetailSetViewed, program_kwarg="partnerprogram_pk"),
    ),
    path(
        "<int:partnerprogram_pk>/news/<int:pk>/set_liked/",
        program_view(NewsDetailSetLiked, program_kwarg="partnerprogram_pk"),
    ),
    path(
        "<int:pk>/filters/", program_view(ProgramFiltersAPIView), name="program-filters"
    ),
    path(
        "<int:pk>/projects/filter/",
        program_view(ProgramProjectFilterAPIView),
        name="program-projects-filter",
    ),
    path(
        "<int:pk>/projects/",
        program_view(PartnerProgramProjectsAPIView),
        name="partner-program-projects",
    ),
    path(
        "<int:pk>/projects/apply/",
        program_view(PartnerProgramProjectApplyView),
        name="partner-program-project-apply",
    ),
    path(
        "<int:pk>/export-projects/",
        PartnerProgramExportProjectsAPIView.as_view(),
        name="partner-program-export-projects",
    ),
    path(
        "<int:pk>/export-rates/",
        PartnerProgramExportRatesAPIView.as_view(),
        name="partner-program-export-rates",
    ),
]

if settings.NEXTGEN_SURFACE_ENABLED:
    urlpatterns += [
        path(
            "managed/",
            ManagedProgramListView.as_view(),
            name="managed-program-list",
        ),
        path(
            "<int:program_id>/manager-overview/",
            ManagerProgramOverviewView.as_view(),
            name="manager-overview",
        ),
        path(
            "<int:program_id>/evaluations/",
            ProgramEvaluationListView.as_view(),
            name="evaluation-list",
        ),
        path(
            "<int:program_id>/evaluations/<int:evaluation_id>/",
            ProgramEvaluationDetailView.as_view(),
            name="evaluation-detail",
        ),
        path(
            "<int:program_id>/submission-assignments/",
            ProgramSubmissionAssignmentListCreateView.as_view(),
            name="submission-assignment-list-create",
        ),
        path(
            "<int:program_id>/applications/my/",
            MyProgramApplicationView.as_view(),
            name="my-application",
        ),
        path(
            "<int:program_id>/applications/",
            ProgramApplicationCreateView.as_view(),
            name="application-create",
        ),
    ]
