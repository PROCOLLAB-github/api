from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from partner_programs.models import PartnerProgram
from partner_programs.pagination import ProjectAnalyticsAttentionPagination
from partner_programs.serializers.project_analytics_attention import ProjectAnalyticsAttentionQuerySerializer
from partner_programs.services.program_registrations import (
    registration_answer_rows,
    registration_participant_name,
    registration_programs_for,
    registration_queryset,
    search_registrations,
)


class ProgramParticipantSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    user_id = serializers.IntegerField(allow_null=True)
    full_name = serializers.SerializerMethodField()
    email = serializers.CharField(source="user.email", allow_null=True)
    registered_at = serializers.DateTimeField(source="datetime_created")

    def get_full_name(self, registration):
        return registration_participant_name(registration)


class ProgramParticipantRegistrationView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "head", "options"]

    def registrations(self, program_id):
        if not registration_programs_for(self.request.user).filter(pk=program_id).exists():
            get_object_or_404(PartnerProgram.objects.only("id"), pk=program_id)
            raise PermissionDenied("У вас нет доступа к списку участников этой программы.")
        return registration_queryset().filter(partner_program_id=program_id)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response


class ProgramParticipantListView(ProgramParticipantRegistrationView):
    def get(self, request, program_id):
        registrations = self.registrations(program_id).only(
            "id", "user_id", "datetime_created", "user__first_name",
            "user__last_name", "user__patronymic", "user__email",
        ).order_by("-datetime_created", "-pk")
        query = ProjectAnalyticsAttentionQuerySerializer(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        registrations = search_registrations(registrations, query.validated_data["search"])
        paginator = ProjectAnalyticsAttentionPagination(query.validated_data)
        page = paginator.paginate_queryset(registrations, request, view=self)
        return paginator.get_paginated_response(ProgramParticipantSerializer(page, many=True).data)


class ProgramParticipantAnswersView(ProgramParticipantRegistrationView):
    def get(self, request, program_id, registration_id):
        registration = get_object_or_404(
            self.registrations(program_id).select_related("partner_program"), pk=registration_id
        )
        return Response({
            **ProgramParticipantSerializer(registration).data,
            "answers": registration_answer_rows(registration),
        })
