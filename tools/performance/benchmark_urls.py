"""Synchronous control reachable only through the isolated HTTP benchmark."""

from django.urls import path

from core.utils import build_xlsx_download_response
from partner_programs.participant_export_views import ParticipantExportQuery, ParticipantExportView
from partner_programs.services.participant_export_jobs import participant_export_rows
from partner_programs.services.participants_excel import export_participant_workbook
from procollab.urls import urlpatterns as production_urls

from .http_workload import SYNC_EXPORT_PATH
from .isolation import TEST_DATABASE, require_isolated_settings


class SyncParticipantExportView(ParticipantExportView):
    def get(self, request, program_id):
        require_isolated_settings(database_name=TEST_DATABASE)
        program = self.export_program(program_id)
        query = ParticipantExportQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        rows = participant_export_rows(program.pk, search=query.validated_data["search"])
        return build_xlsx_download_response(
            export_participant_workbook(rows),
            base_name=f"program-{program.pk}-participants",
        )


urlpatterns = [
    path(
        SYNC_EXPORT_PATH.lstrip("/").format(program_id="<int:program_id>"),
        SyncParticipantExportView.as_view(),
    ),
    *production_urls,
]
