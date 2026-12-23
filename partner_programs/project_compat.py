"""Read-only responses for cached project clients from before the retirement."""

from django.utils.cache import add_never_cache_headers
from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from partner_programs.models import PartnerProgram, PartnerProgramUserProfile
from partner_programs.services.evaluation_access import is_evaluation_manager
from partner_programs.services.role_analytics import participant_project_links


class ProjectClientRead(APIView):
    permission_classes = [IsAuthenticated]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response

    def handle_exception(self, exc):
        if not isinstance(exc, APIException):
            return super().handle_exception(exc)
        response = super().handle_exception(exc)
        code = exc.default_code
        errors = []
        detail = str(exc.detail)
        if isinstance(exc, ValidationError):
            code, detail = "validation_error", "Проверьте данные запроса."
            errors = [
                dict(path=key, code="invalid", detail=str(value[0]), field_id=None)
                for key, value in exc.detail.items()
            ]
        elif response.status_code == 401:
            code = "authentication_required"
        response.data = dict(code=code, detail=detail, errors=errors, meta={})
        return response


class ProjectContextView(ProjectClientRead):
    """Preserve project IDs and the program-specific link, never fall back to another team."""

    def get(self, request, pk):
        if not 0 < pk < 2**53:
            raise NotFound()
        program = PartnerProgram.objects.filter(pk=pk).first()
        if not program or (
            program.draft and not is_evaluation_manager(request.user, program)
        ):
            raise NotFound()
        links = list(
            participant_project_links(program, request.user)
            .select_related("project")
            .order_by("pk")[:2]
        )
        if len(links) > 1:
            return Response(
                dict(
                    code="ambiguous_application",
                    detail="Связи заявок требуют проверки организатором.",
                    errors=[],
                    meta={},
                ),
                status=409,
            )
        link = links[0] if links else None
        deadline = program.get_project_submission_deadline()
        return Response(
            dict(
                program_id=program.pk,
                storage_mode="legacy_project",
                is_registered=PartnerProgramUserProfile.objects.filter(
                    partner_program=program, user=request.user
                ).exists(),
                is_competitive=program.is_competitive,
                submission_open=program.is_project_submission_open(),
                submission_deadline=deadline.isoformat().replace("+00:00", "Z")
                if deadline
                else None,
                can_create=False,
                blocked_reason="already_has_application" if link else "legacy_mode",
                current_application=dict(
                    kind="legacy_project",
                    program_id=program.pk,
                    project_id=link.project_id,
                    program_link_id=link.pk,
                    name=link.project.name,
                )
                if link
                else None,
            )
        )


class InboxQuery(serializers.Serializer):
    limit = serializers.IntegerField(min_value=1, max_value=100, default=20)
    offset = serializers.IntegerField(min_value=0, default=0)
    status = serializers.ChoiceField(
        choices=["pending", "accepted", "declined"], default="pending"
    )


class EmptyInvitationInbox(ProjectClientRead):
    """An old open notifications panel polls this URL until the next reload."""

    def get(self, request):
        query = InboxQuery(data=request.query_params)
        unknown = set(request.query_params) - set(query.fields)
        if unknown:
            raise ValidationError({key: ["Неизвестное поле."] for key in sorted(unknown)})
        query.is_valid(raise_exception=True)
        offset, limit = query.validated_data["offset"], query.validated_data["limit"]
        previous = None
        if offset:
            params = request.query_params.copy()
            params["offset"], params["limit"] = max(0, offset - limit), limit
            previous = request.build_absolute_uri("?" + params.urlencode())
        return Response(dict(count=0, next=None, previous=previous, results=[]))
