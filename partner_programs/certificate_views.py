from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from partner_programs.certificate_models import ProgramCertificate
from partner_programs.program_evaluation_views import ProgramEvaluationView
from partner_programs.services import certificate_operations as operations
from partner_programs.services import certificates as service
from partner_programs.services.certificate_journal import (
    CertificateJournal,
    published_archive,
    queue_selection,
)
from partner_programs.services.evaluation_access import managed_program


class CertificateSettingsView(ProgramEvaluationView):
    def get(self, request, pk):
        return Response(service.state(managed_program(pk, request.user)))

    @transaction.atomic
    def put(self, request, pk):
        program = managed_program(pk, request.user, lock=True)
        config = service.draft_for_update(program, request.data)
        service.save_draft(program, config, request.data.get("draft"))
        return Response(service.state(program))


class CertificateAssetView(ProgramEvaluationView):
    def post(self, request, pk):
        program = managed_program(pk, request.user)
        asset = service.upload_asset(
            program, request.data.get("kind"), request.FILES.get("file")
        )
        return Response(service.asset_data(asset), status=201)

    def get(self, request, pk, asset_id):
        program = managed_program(pk, request.user)
        return operations.asset_response(program, asset_id)


class CertificatePreviewView(ProgramEvaluationView):
    def post(self, request, pk):
        program = managed_program(pk, request.user)
        content = operations.preview_pdf(program, request.data)
        return operations.pdf_response(content, "certificate-preview")


class CertificateTestView(ProgramEvaluationView):
    def post(self, request, pk):
        program = managed_program(pk, request.user)
        operations.request_test_email(program, request.user, request.data)
        return Response({"detail": operations.TEST_EMAIL_QUEUED}, status=202)


class CertificateActivateView(ProgramEvaluationView):
    @transaction.atomic
    def post(self, request, pk):
        program = managed_program(pk, request.user, lock=True)
        operations.activate(
            program, request.data, request.build_absolute_uri("/").rstrip("/")
        )
        return Response(service.state(program), status=201)


class CertificateQueueView(ProgramEvaluationView):
    @transaction.atomic
    def post(self, request, pk, action):
        program = managed_program(pk, request.user, lock=True)
        operations.set_queue_state(program, action)
        return Response(service.state(program))


class CertificateJournalView(ProgramEvaluationView):
    def get(self, request, pk):
        program = managed_program(pk, request.user)
        return Response(CertificateJournal(program, request.query_params).data())


class CertificateSelectionView(ProgramEvaluationView):
    @transaction.atomic
    def post(self, request, pk):
        program = managed_program(pk, request.user, lock=True)
        result = queue_selection(
            program, request.data, request.build_absolute_uri("/").rstrip("/")
        )
        return Response(result, status=202)


class CertificateRetryView(ProgramEvaluationView):
    @transaction.atomic
    def post(self, request, pk):
        program = managed_program(pk, request.user, lock=True)
        count = operations.retry_failed(program, request.data)
        return Response({"count": count}, status=202)


class CertificateDownloadView(ProgramEvaluationView):
    @transaction.atomic
    def post(self, request, pk, certificate_id):
        program = managed_program(pk, request.user, lock=True)
        return operations.updated_pdf(
            program,
            certificate_id,
            request.data,
            request.build_absolute_uri("/").rstrip("/"),
        )

    def get(self, request, pk, certificate_id):
        program = managed_program(pk, request.user)
        return operations.published_pdf(program, certificate_id)


class CertificateArchiveView(ProgramEvaluationView):
    @transaction.atomic
    def post(self, request, pk):
        program = managed_program(pk, request.user, lock=True)
        return operations.selected_archive(
            program, request.data, request.build_absolute_uri("/").rstrip("/")
        )

    def get(self, request, pk):
        program = managed_program(pk, request.user)
        rows = CertificateJournal(program, request.query_params).rows
        return published_archive(rows)


class MyCertificatesView(ProgramEvaluationView):
    def get(self, request, pk):
        rows = ProgramCertificate.objects.filter(
            program_id=pk, user=request.user, pdf__isnull=False
        )
        return Response(
            [
                {
                    "id": row.pk,
                    "issued_at": row.created_at,
                    "url": request.build_absolute_uri(
                        f"/programs/{pk}/certificates/download/{row.download_token}/"
                    ),
                }
                for row in rows.defer("pdf")
            ]
        )


class PublicCertificateDownloadView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, pk, token):
        row = get_object_or_404(
            ProgramCertificate, program_id=pk, download_token=token, pdf__isnull=False
        )
        response = operations.pdf_response(row.pdf, "certificate-" + str(row.pk)[:8])
        response["Referrer-Policy"] = "no-referrer"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response
