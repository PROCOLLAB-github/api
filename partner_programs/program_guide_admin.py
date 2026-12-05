from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.translation import override
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import ValidationError

from partner_programs.services.program_guides import guide_state, mark_guide_seen


GUIDES_ADMIN_URL = "admin:partner_programs_partnerprogram_guides"


class ProgramGuideAdminMixin:
    def get_urls(self):
        return [
            path(
                "<int:object_id>/guides/",
                self.admin_site.admin_view(self.program_guide_view),
                name="partner_programs_partnerprogram_guides",
            ),
        ] + super().get_urls()

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def program_guide_view(self, request, object_id):
        with override("ru"):
            response = self._program_guide_view(request, object_id)
        response["Referrer-Policy"] = "same-origin"
        return response

    def _program_guide_view(self, request, object_id):
        program = self.get_object(request, str(object_id))
        if program is None or not self.has_change_permission(request, program):
            return HttpResponseForbidden(
                "У вас нет доступа к инструкциям этой программы.",
                content_type="text/plain; charset=utf-8",
            )

        invalid_guide = False
        if request.method == "POST":
            guide = request.POST.get("guide", "")
            try:
                mark_guide_seen(program, request.user, guide)
            except ValidationError:
                invalid_guide = True
            else:
                messages.success(request, "Инструкция отмечена как просмотренная.")
                return redirect(GUIDES_ADMIN_URL, program.pk)

        request.current_app = self.admin_site.name
        return render(
            request,
            "partner_programs/admin/program_guides.html",
            {
                **self.admin_site.each_context(request),
                "title": "Инструкции организатора",
                "opts": self.model._meta,
                "program": program,
                "state": guide_state(program, request.user),
                "invalid_guide": invalid_guide,
                "change_url": reverse(
                    "admin:partner_programs_partnerprogram_change", args=[program.pk]
                ),
            },
            status=400 if invalid_guide else 200,
        )
