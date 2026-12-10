from django_filters import rest_framework as filters
from django.db import transaction
from rest_framework.exceptions import ValidationError
from rest_framework import generics, permissions, status
from rest_framework.response import Response

from invites.filters import InviteFilter
from invites.models import Invite
from invites.permissions import InviteDecisionPermission, InviteDetailPermission
from invites.querysets import get_visible_invites_queryset
from invites.serializers import InviteDetailSerializer, InviteListSerializer
from invites.workspace_services import (
    ProjectInvitationServiceError,
    accept_project_invitation,
    decline_project_invitation,
    require_project_invitation_capacity,
)
from notifications.events import (
    notify_project_invite_created,
    notify_project_invite_resolved,
)
from projects.models import Project


class InviteList(generics.ListCreateAPIView):
    serializer_class = InviteDetailSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = (filters.DjangoFilterBackend,)
    filterset_class = InviteFilter

    def get_queryset(self):
        return get_visible_invites_queryset(self.request.user).filter(
            is_accepted__isnull=True,
            is_revoked=False,
        )

    def create(self, request, *args, **kwargs):
        serializer = InviteListSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if serializer.validated_data["project"].leader != request.user:
            # additional check that the user is the invite's project's leader
            return Response(status=status.HTTP_403_FORBIDDEN)
        with transaction.atomic():
            project = Project.objects.select_for_update().get(
                pk=serializer.validated_data["project"].pk
            )
            if project.leader_id != request.user.pk:
                return Response(status=status.HTTP_403_FORBIDDEN)
            try:
                require_project_invitation_capacity(project, reserve_pending=True)
            except ProjectInvitationServiceError as exc:
                raise ValidationError({"user": exc.detail}, code=exc.code) from exc
            instance = serializer.save(invited_by=request.user)
            notify_project_invite_created(instance)
        headers = self.get_success_headers(serializer.data)

        # using detailed serializer so that it'll pass User and Project objects detailed
        detailed_data = InviteDetailSerializer(instance, data=serializer.data)
        detailed_data.is_valid()
        return Response(
            detailed_data.data, status=status.HTTP_201_CREATED, headers=headers
        )


class InviteDetail(generics.RetrieveUpdateDestroyAPIView):
    queryset = Invite.objects.get_invite_for_list_view()
    serializer_class = InviteDetailSerializer
    permission_classes = [InviteDetailPermission]

    def perform_destroy(self, instance):
        with transaction.atomic():
            notify_project_invite_resolved(
                instance,
                actor=self.request.user,
                status="revoked",
            )
            instance.delete()


class InviteAccept(generics.GenericAPIView):
    queryset = Invite.objects.get_invite_for_list_view()
    serializer_class = InviteDetailSerializer
    permission_classes = [InviteDecisionPermission]

    def post(self, request, *args, **kwargs):
        invite = self.get_object()  # type: Invite
        try:
            accept_project_invitation(
                invitation_id=invite.pk,
                actor=request.user,
            )
        except ProjectInvitationServiceError as exc:
            return Response(
                {"detail": exc.detail},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_200_OK)


class InviteDecline(generics.GenericAPIView):
    queryset = Invite.objects.get_invite_for_list_view()
    serializer_class = InviteDetailSerializer
    permission_classes = [InviteDecisionPermission]

    def post(self, request, *args, **kwargs):
        invite = self.get_object()
        try:
            decline_project_invitation(
                invitation_id=invite.pk,
                actor=request.user,
            )
        except ProjectInvitationServiceError as exc:
            return Response(
                {"detail": exc.detail},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_200_OK)
