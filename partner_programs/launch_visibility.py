from functools import wraps

from django.db.models import Q
from django.utils.cache import add_never_cache_headers
from rest_framework.exceptions import NotFound
from rest_framework.permissions import BasePermission, SAFE_METHODS

from partner_programs.models import PartnerProgram, PartnerProgramProject
from partner_programs.services.evaluation_access import is_evaluation_manager


def enforce_launch_visibility(request, program, *, allow_news=False):
    if program is None or not (
        program.launch_managed or (program.draft and program.solution_storage_mode == "solution")
    ):
        return
    request._request.private_program_launch = True
    if program.draft and (
        not is_evaluation_manager(request.user, program)
        or (request.method not in SAFE_METHODS and not allow_news)
    ):
        raise NotFound()


def apply_launch_cache_control(request, response):
    if getattr(request, "private_program_launch", False):
        add_never_cache_headers(response)
    return response


def program_view(view_class, *, program_kwarg="pk", project_link=False, allow_news=False):
    """Apply draft visibility after authentication, preserving the existing view rules."""

    class DraftVisibility(BasePermission):
        def has_permission(self, request, view):
            key = getattr(view, "kwargs", {}).get(program_kwarg)
            if key is None:
                # Schema generation checks permissions without a concrete URL.
                return True
            programs = PartnerProgram.objects.filter(
                Q(launch_managed=True) | Q(draft=True, solution_storage_mode="solution")
            )
            if project_link:
                programs = programs.filter(
                    pk__in=PartnerProgramProject.objects.filter(pk=key).values(
                        "partner_program_id"
                    )
                )
            else:
                programs = programs.filter(pk=key)
            enforce_launch_visibility(request, programs.first(), allow_news=allow_news)
            return True

    view = view_class.as_view(
        permission_classes=[DraftVisibility, *view_class.permission_classes]
    )

    @wraps(view)
    def dispatch(request, *args, **kwargs):
        return apply_launch_cache_control(request, view(request, *args, **kwargs))

    return dispatch
