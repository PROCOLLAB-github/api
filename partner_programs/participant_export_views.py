from rest_framework import serializers, status
from rest_framework.response import Response

from partner_programs.participant_registration_views import ProgramParticipantRegistrationView
from partner_programs.serializers.participants import ParticipantExportSelection, ParticipantListQuery
from partner_programs.services import participant_export_jobs as jobs


class ParticipantExportQuery(ParticipantListQuery):
    search = serializers.CharField(allow_blank=True, default="", max_length=jobs.MAX_SEARCH_LENGTH)


class ParticipantExportRequest(ParticipantExportSelection):
    query = ParticipantExportQuery()

    def validate(self, attrs):
        query = attrs.pop("query")
        return {"query": query, "selection": super().validate(attrs)}


class ParticipantExportView(ProgramParticipantRegistrationView):
    def export_program(self, program_id):
        return jobs.get_export_program(self.request.user, program_id, jobs.CABINET_SOURCE)


class ParticipantExportJobsView(ParticipantExportView):
    http_method_names = ["get", "post", "head", "options"]
    selection_required = False

    def get(self, request, program_id):
        program = self.export_program(program_id)
        job = jobs.latest_export_job(program, request.user, source=jobs.CABINET_SOURCE)
        return Response({"job": jobs.job_payload(job) if job else None})

    def post(self, request, program_id):
        program = self.export_program(program_id)
        data = ParticipantExportRequest(data=request.data)
        data.is_valid(raise_exception=True)
        if self.selection_required != bool(data.validated_data["selection"]):
            raise serializers.ValidationError(
                {"detail": "Используйте подходящее действие выгрузки участников."}
            )
        try:
            job = jobs.create_export_job(
                program, request.user, source=jobs.CABINET_SOURCE, **data.validated_data,
            )
        except jobs.ParticipantExportBusy as error:
            return Response({"detail": str(error)}, status=status.HTTP_409_CONFLICT)
        return Response(jobs.job_payload(job), status=status.HTTP_202_ACCEPTED)


class ParticipantExportJobView(ParticipantExportView):
    def get(self, request, program_id, job_id):
        program = self.export_program(program_id)
        job = jobs.get_export_job(program, request.user, job_id, source=jobs.CABINET_SOURCE)
        return Response(jobs.job_payload(job))


class ParticipantExportDownloadView(ParticipantExportView):
    def get(self, request, program_id, job_id):
        program = self.export_program(program_id)
        job = jobs.get_export_job(program, request.user, job_id, source=jobs.CABINET_SOURCE)
        if job.status == jobs.EXPIRED:
            return Response({"detail": job.detail}, status=status.HTTP_410_GONE)
        if job.status != jobs.READY:
            return Response(
                {"detail": job.detail or "Выгрузка ещё готовится."}, status=status.HTTP_409_CONFLICT,
            )
        return jobs.export_download_response(job)
