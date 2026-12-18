from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from partner_programs.models import PartnerProgram
from partner_programs.pagination import ProjectAnalyticsAttentionPagination
from partner_programs.serializers.participants import ParticipantListQuery
from partner_programs.services.program_registrations import (
    filter_participant_rows,
    has_registration_answers,
    participant_region_options,
    registration_answer_rows,
    registration_participant_name,
    registration_programs_for,
    registration_queryset,
    with_participant_region,
)


class ProgramParticipantSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    user_id = serializers.IntegerField(allow_null=True)
    full_name = serializers.SerializerMethodField()
    email = serializers.CharField(source="user.email", allow_null=True)
    registered_at = serializers.DateTimeField(source="datetime_created")

    def get_full_name(self, registration):
        return registration_participant_name(registration)


class ProgramParticipantListSerializer(ProgramParticipantSerializer):
    city = serializers.CharField(source="user.city", allow_null=True)
    region = serializers.SerializerMethodField()
    last_activity = serializers.DateTimeField(source="user.last_activity", allow_null=True)

    has_registration_answers = serializers.SerializerMethodField()

    def get_has_registration_answers(self, registration):
        return has_registration_answers(registration)

    def get_region(self, registration):
        return registration.participant_region or None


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
    selection_only = False

    def get(self, request, program_id):
        registrations = with_participant_region(self.registrations(program_id)).only(
            "id", "user_id", "datetime_created", "user__first_name",
            "user__last_name", "user__patronymic", "user__email", "user__city",
            "user__last_activity", "partner_program_data",
        )
        query = ParticipantListQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        rows = filter_participant_rows(registrations, query.validated_data)
        if self.selection_only:
            ids = list(rows.values_list("pk", flat=True)[:10001])
            if len(ids) > 10000:
                raise serializers.ValidationError(
                    {"detail": "Уточните фильтр. За один раз можно выбрать до 10 000 участников."}
                )
            return Response({"ids": ids})
        paginator = ProjectAnalyticsAttentionPagination(query.validated_data)
        page = paginator.paginate_queryset(rows, request, view=self)
        response = paginator.get_paginated_response(ProgramParticipantListSerializer(page, many=True).data)
        response.data.update(
            total_count=registrations.count(),
            region_options=participant_region_options(registrations),
        )
        return response


class ProgramParticipantAnswersView(ProgramParticipantRegistrationView):
    def get(self, request, program_id, registration_id):
        registration = get_object_or_404(
            self.registrations(program_id).select_related("partner_program"), pk=registration_id
        )
        return Response({
            **ProgramParticipantSerializer(registration).data,
            "answers": registration_answer_rows(registration),
        })
