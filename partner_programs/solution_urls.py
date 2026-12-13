from django.urls import path

from partner_programs.permissions import program_view
from partner_programs.solution_action_api import SolutionActionView
from partner_programs.solution_case_action_api import SolutionCaseChangeView
from partner_programs.solution_history_api import SolutionHistoryView
from partner_programs.solution_member_action_api import SolutionMemberRemovalView
from partner_programs.solution_archive_action_api import SolutionArchiveView
from partner_programs.solution_registration_action_api import (
    SolutionRegistrationRemovalView,
    SolutionRegistrationRemovalHistoryView,
)
from partner_programs.solution_publication_api import (
    PublishedSolutionListView,
    PublishedSolutionDetailView,
)
from partner_programs.solution_attention_api import SolutionExpertReminderView
from partner_programs.solution_analytics_api import (
    SolutionCaseAnalyticsView,
    SolutionManagerAnalyticsView,
    SolutionManagerAssignmentsView,
    SolutionManagerAssignmentView,
    SolutionManagerSolutionsView,
    SolutionManagerExportView,
)
from project_rates.solution_evaluation_api import (
    SolutionRatingsView,
    SolutionRatingView,
    SolutionExpertAssignmentsView,
    SolutionAllocationView,
    SolutionAllocationApplyView,
    SolutionQuotaView,
    SolutionResultsView,
    SolutionResultsExportView,
)
from partner_programs.solution_submission_api import SolutionSubmitView
from partner_programs.solution_form_api import ManagedSolutionFormView, SolutionFormView
from partner_programs.solution_invitation_api import SolutionInvitationsView
from partner_programs.solution_api import (
    SolutionCaptainView,
    SolutionContextView,
    SolutionDetailView,
    SolutionLeaveView,
    SolutionListCreateView,
    SolutionMemberView,
)


urlpatterns = [
    path(
        "<int:pk>/published-solutions/",
        program_view(PublishedSolutionListView),
    ),
    path(
        "<int:pk>/published-solutions/<int:solution_id>/",
        program_view(PublishedSolutionDetailView),
    ),
    path(
        "<int:pk>/management/solution-analytics/attention/solutions-awaiting-evaluation/reminder-preview/",
        program_view(SolutionExpertReminderView),
    ),
    path(
        "<int:pk>/management/solution-analytics/attention/solutions-awaiting-evaluation/reminders/",
        program_view(SolutionExpertReminderView, reminder_action="confirm"),
    ),
    path(
        "<int:pk>/management/solution-analytics/",
        program_view(SolutionManagerAnalyticsView),
    ),
    path(
        "<int:pk>/management/solution-analytics/assignments/",
        program_view(SolutionManagerAssignmentsView),
    ),
    path(
        "<int:pk>/management/solution-analytics/assignments/<int:assignment_id>/",
        program_view(SolutionManagerAssignmentView),
    ),
    path(
        "<int:pk>/management/solution-analytics/solutions/",
        program_view(SolutionManagerSolutionsView),
    ),
    path(
        "<int:pk>/management/solution-analytics/export/",
        program_view(SolutionManagerExportView),
    ),
    path(
        "<int:pk>/management/solution-cases/",
        program_view(SolutionCaseAnalyticsView),
        name="solution-case-analytics",
    ),
    path(
        "<int:pk>/management/solution-evaluation/allocation/",
        program_view(SolutionAllocationView),
    ),
    path(
        "<int:pk>/management/solution-evaluation/allocation/apply/",
        program_view(SolutionAllocationApplyView),
    ),
    path(
        "<int:pk>/management/solution-evaluation/quota/",
        program_view(SolutionQuotaView),
    ),
    path(
        "<int:pk>/management/solution-results/",
        program_view(SolutionResultsView),
    ),
    path(
        "<int:pk>/management/solution-results/export/",
        program_view(SolutionResultsExportView),
    ),
    path(
        "<int:pk>/solution-evaluation/",
        program_view(SolutionRatingsView),
    ),
    path(
        "<int:pk>/solutions/<int:solution_id>/evaluation/",
        program_view(SolutionRatingView),
    ),
    path(
        "<int:pk>/management/solution-evaluation/experts/<int:expert_id>/assignments/",
        program_view(SolutionExpertAssignmentsView),
    ),
    path(
        "<int:pk>/solution-form/",
        program_view(SolutionFormView),
    ),
    path(
        "<int:pk>/management/solution-form/",
        program_view(ManagedSolutionFormView),
    ),
    path(
        "<int:pk>/solution-context/",
        program_view(SolutionContextView),
    ),
    path(
        "<int:pk>/solutions/",
        program_view(SolutionListCreateView),
    ),
    path(
        "<int:pk>/solutions/<int:solution_id>/",
        program_view(SolutionDetailView),
    ),
    path(
        "<int:pk>/solutions/<int:solution_id>/submit/",
        program_view(SolutionSubmitView),
    ),
    path(
        "<int:pk>/solutions/<int:solution_id>/members/<int:user_id>/",
        program_view(SolutionMemberView),
    ),
    path(
        "<int:pk>/solutions/<int:solution_id>/leave/",
        program_view(SolutionLeaveView),
    ),
    path(
        "<int:pk>/solutions/<int:solution_id>/captain/",
        program_view(SolutionCaptainView),
    ),
    path(
        "<int:pk>/solutions/<int:solution_id>/invitations/",
        program_view(SolutionInvitationsView),
    ),
    path(
        "<int:pk>/management/solutions/<int:solution_id>/case/preview/",
        program_view(SolutionCaseChangeView),
    ),
    path(
        "<int:pk>/management/solutions/<int:solution_id>/members/remove/preview/",
        program_view(SolutionMemberRemovalView),
    ),
    path(
        "<int:pk>/management/solutions/<int:solution_id>/members/remove/apply/",
        program_view(SolutionMemberRemovalView, apply_action=True),
    ),
    path(
        "<int:pk>/management/solutions/<int:solution_id>/history/",
        program_view(SolutionHistoryView),
    ),
    path(
        "<int:pk>/management/solutions/<int:solution_id>/history/<int:change_id>/",
        program_view(SolutionHistoryView),
    ),
    path(
        "<int:pk>/management/solutions/<int:solution_id>/case/apply/",
        program_view(SolutionCaseChangeView, apply_action=True),
    ),
    path(
        "<int:pk>/management/solutions/actions/preview/",
        program_view(SolutionActionView),
    ),
    path(
        "<int:pk>/management/registrations/remove/preview/",
        program_view(SolutionRegistrationRemovalView),
    ),
    path(
        "<int:pk>/management/registrations/remove/apply/",
        program_view(SolutionRegistrationRemovalView, apply_action=True),
    ),
    path(
        "<int:pk>/management/registrations/removals/",
        program_view(SolutionRegistrationRemovalHistoryView),
    ),
    path(
        "<int:pk>/management/registrations/removals/<int:audit_id>/",
        program_view(SolutionRegistrationRemovalHistoryView),
    ),
    path(
        "<int:pk>/management/solutions/archive/preview/",
        program_view(SolutionArchiveView),
    ),
    path(
        "<int:pk>/management/solutions/archive/apply/",
        program_view(SolutionArchiveView, apply_action=True),
    ),
    path(
        "<int:pk>/management/solutions/actions/apply/",
        program_view(SolutionActionView, apply_action=True),
    ),
]
