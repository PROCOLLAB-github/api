# Roadmap: DEV-073

from functools import partial

from django.conf import settings
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, QuerySet
from django.http import HttpRequest
from django.template.loader import render_to_string
from django.urls import path, reverse
from django.utils import timezone

from core.utils import XlsxFileToExport, build_xlsx_download_response
from mailing.views import MailingTemplateRender
from partner_programs import solution_admin  # noqa: F401
from partner_programs.attention_admin import program_attention_page
from partner_programs.solution_management_admin import solution_management_page
from partner_programs.admin_certificates import ProgramCertificatesAdminMixin
from partner_programs.admin_publication import (
    NonCaseFieldAdminForm,
    NonCaseFieldInlineFormSet,
    ProgramPublicationAdminMixin,
)
from partner_programs.admin_registration import ProgramRegistrationAdminMixin
from partner_programs.registration_connection_admin import RegistrationConnectionAdminMixin
from partner_programs.constants import PROGRAM_CASE_FIELD_NAME
from partner_programs.organizer_admin import ORGANIZERS_ADMIN_URL, ProgramOrganizersAdminMixin
from partner_programs.models import (
    Application,
    Evaluation,
    EvaluationAmendment,
    EvaluationScore,
    PartnerProgram,
    PartnerProgramField,
    PartnerProgramFieldValue,
    PartnerProgramMaterial,
    PartnerProgramProject,
    PartnerProgramUserProfile,
    Submission,
    SubmissionExpertAssignment,
    Team,
    TeamInvite,
    TeamMember,
)
from partner_programs.participant_export_admin import (
    participant_export_download,
    participant_export_page,
    participant_export_status,
)
from partner_programs.participant_removal_admin import RegistrationRemovalAdminMixin
from partner_programs.program_evaluation_admin import (
    program_criteria_page,
    program_results_export,
    program_results_page,
)
from partner_programs.program_evaluation_experts_admin import program_experts_page
from partner_programs.program_guide_admin import GUIDES_ADMIN_URL, ProgramGuideAdminMixin
from partner_programs.project_case_admin import program_project_case_change
from partner_programs.project_detach_admin import program_project_detach
from partner_programs.project_manual_submission_admin import program_project_manual_submission
from partner_programs.project_field_admin import (
    ADMIN_PROJECT_FIELDS,
    program_project_fields_page,
)
from partner_programs.services.project_field_definitions import project_field_has_answers
from partner_programs.program_material_admin import (
    ADMIN_MATERIALS,
    ProgramMaterialAdminMixin,
    program_material_urls,
)
from partner_programs.program_projects_admin import (
    program_project_page,
    program_projects_export,
    program_projects_for_admin,
    program_projects_page,
)
from partner_programs.services import prepare_project_scores_export_data
from partner_programs.forms import ProgramFieldValueInlineFormSet
from partner_programs.services.case_fields import case_field_has_values
from partner_programs.services.evaluation_access import is_evaluation_manager
from partner_programs.services.participant_export_jobs import ADMIN_SOURCE, get_export_program, participant_export_rows
from partner_programs.services.participants_excel import export_admin_participant_workbook
from partner_programs.services.program_registrations import (
    SCOPED_ADMIN_GROUP,
    can_administer_registrations,
    registration_answer_rows,
    registration_participant_name,
    registration_programs_for,
    registration_queryset,
    search_registrations,
)
from projects.models import Project
from projects.team_policy import FROZEN_SUBMISSION, FROZEN_SUBMISSION_MESSAGE, is_frozen_submission


def register_nextgen_admin(model):
    """Registers future-domain models only where their runtime surface is enabled."""

    def decorator(admin_class):
        if settings.NEXTGEN_SURFACE_ENABLED:
            admin.site.register(model, admin_class)
        return admin_class

    return decorator


@register_nextgen_admin(Application)
class ApplicationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "program",
        "user",
        "created_by",
        "participation_mode",
        "status",
        "project",
        "submitted_at",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "status",
        "participation_mode",
        "program",
        "created_at",
    )
    search_fields = (
        "user__email",
        "created_by__email",
        "program__name",
        "program__tag",
        "project__name",
    )
    raw_id_fields = (
        "program",
        "user",
        "created_by",
        "project",
    )
    readonly_fields = (
        "created_at",
        "updated_at",
    )
    date_hierarchy = "created_at"


@register_nextgen_admin(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "application",
        "get_program",
        "name",
        "captain",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "application__program",
        "created_at",
    )
    search_fields = (
        "name",
        "captain__email",
        "captain__first_name",
        "captain__last_name",
        "application__program__name",
        "application__program__tag",
        "=application__id",
    )
    raw_id_fields = (
        "application",
        "captain",
    )
    readonly_fields = (
        "created_at",
        "updated_at",
    )
    list_select_related = (
        "application",
        "application__program",
        "captain",
    )
    date_hierarchy = "created_at"

    @admin.display(description="Программа", ordering="application__program")
    def get_program(self, obj):
        return obj.application.program


@register_nextgen_admin(TeamMember)
class TeamMemberAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "team",
        "get_program",
        "user",
        "role",
        "status",
        "invited_by",
        "joined_at",
        "created_at",
    )
    list_filter = (
        "role",
        "status",
        "team__application__program",
        "created_at",
    )
    search_fields = (
        "user__email",
        "user__first_name",
        "user__last_name",
        "team__name",
        "team__application__program__name",
        "team__application__program__tag",
    )
    raw_id_fields = (
        "team",
        "user",
        "invited_by",
    )
    readonly_fields = (
        "created_at",
        "updated_at",
    )
    list_select_related = (
        "team",
        "team__application",
        "team__application__program",
        "user",
        "invited_by",
    )
    date_hierarchy = "created_at"

    @admin.display(description="Программа", ordering="team__application__program")
    def get_program(self, obj):
        return obj.team.application.program


@register_nextgen_admin(TeamInvite)
class TeamInviteAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "team",
        "get_program",
        "user",
        "invited_by",
        "status",
        "resolved_at",
        "created_at",
    )
    list_filter = (
        "status",
        "team__application__program",
        "created_at",
    )
    search_fields = (
        "user__email",
        "user__first_name",
        "user__last_name",
        "invited_by__email",
        "team__name",
        "team__application__program__name",
        "team__application__program__tag",
    )
    raw_id_fields = (
        "team",
        "user",
        "invited_by",
    )
    readonly_fields = (
        "created_at",
        "updated_at",
    )
    list_select_related = (
        "team",
        "team__application",
        "team__application__program",
        "user",
        "invited_by",
    )
    date_hierarchy = "created_at"

    @admin.display(description="Программа", ordering="team__application__program")
    def get_program(self, obj):
        return obj.team.application.program


@register_nextgen_admin(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "application",
        "program",
        "submitted_by",
        "title",
        "status",
        "stage_key",
        "version",
        "submitted_at",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "status",
        "program",
        "stage_key",
        "created_at",
    )
    search_fields = (
        "title",
        "submitted_by__email",
        "submitted_by__first_name",
        "submitted_by__last_name",
        "program__name",
        "program__tag",
        "=application__id",
    )
    raw_id_fields = (
        "application",
        "program",
        "submitted_by",
    )
    readonly_fields = (
        "created_at",
        "updated_at",
    )
    date_hierarchy = "created_at"


@register_nextgen_admin(SubmissionExpertAssignment)
class SubmissionExpertAssignmentAdmin(admin.ModelAdmin):
    list_display = (
        "submission",
        "expert",
        "status",
        "assigned_by",
        "assigned_at",
        "completed_at",
        "revoked_at",
    )
    list_filter = (
        "status",
        "submission__program",
        "assigned_at",
        "completed_at",
        "revoked_at",
    )
    search_fields = (
        "=submission__id",
        "submission__title",
        "submission__program__name",
        "submission__program__tag",
        "expert__user__email",
        "expert__user__first_name",
        "expert__user__last_name",
        "assigned_by__email",
    )
    raw_id_fields = (
        "submission",
        "expert",
        "assigned_by",
        "revoked_by",
    )
    readonly_fields = (
        "assigned_at",
        "created_at",
        "updated_at",
    )
    list_select_related = (
        "submission",
        "submission__program",
        "expert",
        "expert__user",
        "assigned_by",
        "revoked_by",
    )
    date_hierarchy = "assigned_at"


@register_nextgen_admin(Evaluation)
class EvaluationAdmin(admin.ModelAdmin):
    list_display = (
        "submission",
        "expert",
        "status",
        "submitted_at",
        "amended_at",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "status",
        "submission__program",
        "submitted_at",
    )
    search_fields = (
        "=submission__id",
        "submission__title",
        "submission__program__name",
        "submission__program__tag",
        "expert__user__email",
        "expert__user__first_name",
        "expert__user__last_name",
    )
    raw_id_fields = (
        "submission",
        "expert",
    )
    readonly_fields = (
        "created_at",
        "updated_at",
        "amended_at",
    )
    list_select_related = (
        "submission",
        "submission__program",
        "expert",
        "expert__user",
    )
    date_hierarchy = "created_at"


@register_nextgen_admin(EvaluationScore)
class EvaluationScoreAdmin(admin.ModelAdmin):
    list_display = (
        "evaluation",
        "criterion",
        "value",
        "criterion_name",
    )
    list_filter = (
        "criterion__partner_program",
        "criterion_type",
        "created_at",
    )
    search_fields = (
        "=evaluation__id",
        "=evaluation__submission__id",
        "criterion__name",
        "criterion_name",
        "evaluation__expert__user__email",
    )
    raw_id_fields = (
        "evaluation",
        "criterion",
    )
    readonly_fields = (
        "criterion_name",
        "criterion_type",
        "min_value",
        "max_value",
        "created_at",
        "updated_at",
    )
    list_select_related = (
        "evaluation",
        "evaluation__submission",
        "evaluation__expert",
        "criterion",
    )
    date_hierarchy = "created_at"


@register_nextgen_admin(EvaluationAmendment)
class EvaluationAmendmentAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "evaluation",
        "changed_by",
        "created_at",
    )
    list_filter = (
        "evaluation__submission__program",
        "created_at",
    )
    search_fields = (
        "=evaluation__id",
        "=evaluation__submission__id",
        "changed_by__email",
    )
    readonly_fields = (
        "evaluation",
        "changed_by",
        "previous_comment",
        "comment",
        "previous_scores",
        "scores",
        "previous_total_score",
        "total_score",
        "created_at",
    )
    list_select_related = (
        "evaluation",
        "evaluation__submission",
        "changed_by",
    )
    date_hierarchy = "created_at"
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PartnerProgramFieldInline(admin.TabularInline):
    model = PartnerProgramField
    form = NonCaseFieldAdminForm
    formset = NonCaseFieldInlineFormSet
    extra = 0

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(name=PROGRAM_CASE_FIELD_NAME)


@admin.register(PartnerProgram)
class PartnerProgramAdmin(
    ProgramPublicationAdminMixin,
    ProgramCertificatesAdminMixin,
    ProgramOrganizersAdminMixin,
    ProgramRegistrationAdminMixin,
    RegistrationConnectionAdminMixin,
    ProgramGuideAdminMixin,
    admin.ModelAdmin,
):
    inlines = [PartnerProgramFieldInline]
    change_form_template = "partner_programs/admin/programs_change_form.html"
    list_display = (
        "id",
        "name",
        "tag",
        "city",
        "participation_format",
        "datetime_created",
    )
    list_display_links = (
        "id",
        "name",
        "tag",
        "city",
        "participation_format",
        "datetime_created",
    )
    search_fields = (
        "name",
        "city",
        "tag",
    )
    list_filter = ("city", "participation_format")

    date_hierarchy = "datetime_started"
    readonly_fields = (
        "datetime_created", "datetime_updated", "solution_storage_mode", "solution_creation_enabled"
    )
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "tag",
                    "description",
                    "city",
                    "program_format",
                    "publication_status",
                    "is_competitive",
                    "solution_storage_mode",
                    "solution_creation_enabled",
                    "projects_availability",
                    "publish_projects_after_finish",
                    "max_project_rates",
                    "is_distributed_evaluation",
                    (
                        "datetime_started",
                        "datetime_registration_ends",
                        "datetime_project_submission_ends",
                        "datetime_evaluation_ends",
                        "datetime_finished",
                    ),
                    (
                        "image_address",
                        "cover_image_address",
                        "mobile_cover_image_address",
                        "advertisement_image_address",
                    ),
                    ("presentation_address", "registration_link", "landing_url"),
                    "image_framing",
                    "data_schema",
                )
            },
        ),
        (
            "Участие и заявки",
            {
                "fields": (
                    "participation_format",
                    ("team_min_size", "team_max_size"),
                    "datetime_application_ends",
                )
            },
        ),
        ("Служебная информация", {"fields": ("datetime_created", "datetime_updated")}),
    )

    def get_list_display(self, request):
        list_display = super().get_list_display(request)
        if settings.NEXTGEN_SURFACE_ENABLED:
            return list_display
        return tuple(field for field in list_display if field != "participation_format")

    def get_list_display_links(self, request, list_display):
        list_display_links = super().get_list_display_links(request, list_display)
        if settings.NEXTGEN_SURFACE_ENABLED or not list_display_links:
            return list_display_links
        return tuple(
            field for field in list_display_links if field != "participation_format"
        )

    def get_list_filter(self, request):
        list_filter = super().get_list_filter(request)
        if settings.NEXTGEN_SURFACE_ENABLED:
            return list_filter
        return tuple(field for field in list_filter if field != "participation_format")

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if settings.NEXTGEN_SURFACE_ENABLED:
            return fieldsets
        return tuple(
            fieldset for fieldset in fieldsets if fieldset[0] != "Участие и заявки"
        )

    def get_queryset(self, request: HttpRequest) -> QuerySet[PartnerProgram]:
        qs = (
            super()
            .get_queryset(request)
            .prefetch_related("managers", "fields")
        )
        if not request.user.is_superuser and request.user.groups.filter(
            name=SCOPED_ADMIN_GROUP
        ).exists():
            qs = qs.filter(Q(managers=request.user) | Q(experts__user=request.user)).distinct()
        return qs

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or is_evaluation_manager(request.user, obj)
        )

    def get_urls(self):
        default_urls = super(PartnerProgramAdmin, self).get_urls()
        solution_admin_view = self.admin_site.admin_view(
            partial(solution_management_page, admin_site=self.admin_site)
        )
        custom_urls = [
            path(
                "program-attention/<int:object_id>/",
                self.admin_site.admin_view(partial(program_attention_page, model_admin=self)),
                name="program_attention",
            ),
            path(
                "solution-management/<int:program_id>/",
                solution_admin_view,
                name="program_solution_management",
            ),
            path(
                "solution-management/<int:program_id>/<str:action>/",
                solution_admin_view,
                name="program_solution_management_action",
            ),
        ] + [
            path(
                f"program-evaluation/<int:object_id>/{route}/",
                self.admin_site.admin_view(partial(view, admin_site=self.admin_site)),
                name=f"program_evaluation_{name}",
            )
            for route, name, view in (
                ("criteria", "criteria", program_criteria_page),
                ("experts", "experts", program_experts_page),
                ("results", "results", program_results_page),
                ("results/export", "results_export", program_results_export),
            )
        ] + [
            path(
                "project-fields/<int:object_id>/",
                self.admin_site.admin_view(partial(program_project_fields_page, admin_site=self.admin_site)),
                name="program_project_fields",
            ),
            path(
                "project-fields/<int:object_id>/<int:field_id>/",
                self.admin_site.admin_view(partial(program_project_fields_page, admin_site=self.admin_site)),
                name="program_project_field",
            ),
            path(
                "program-projects/<int:object_id>/",
                self.admin_site.admin_view(program_projects_page),
                name="program_projects_page",
            ),
            path(
                "program-projects/<int:object_id>/export/",
                self.admin_site.admin_view(program_projects_export),
                name="program_projects_export",
            ),
            path(
                "program-projects/<int:object_id>/<int:link_id>/submit/",
                self.admin_site.admin_view(program_project_manual_submission),
                name="program_project_manual_submission",
            ),
            path(
                "program-projects/<int:object_id>/<int:link_id>/case/",
                self.admin_site.admin_view(program_project_case_change),
                name="program_project_case_change",
            ),
            path(
                "program-projects/<int:object_id>/<int:link_id>/detach/",
                self.admin_site.admin_view(program_project_detach),
                name="program_project_detach",
            ),
            path(
                "program-projects/<int:object_id>/<int:link_id>/",
                self.admin_site.admin_view(program_project_page),
                name="program_project_page",
            ),
            path(
                "participant-export/<int:object_id>/",
                self.admin_site.admin_view(participant_export_page),
                name="participant_export_page",
            ),
            path(
                "participant-export-selection/<int:object_id>/",
                self.admin_site.admin_view(participant_export_page),
                {"selection_required": True},
                name="participant_export_selection_page",
            ),
            path(
                "participant-export/<int:object_id>/<uuid:job_id>/",
                self.admin_site.admin_view(participant_export_status),
                name="participant_export_status",
            ),
            path(
                "participant-export/<int:object_id>/<uuid:job_id>/download/",
                self.admin_site.admin_view(participant_export_download),
                name="participant_export_download",
            ),
            path(
                "export/<int:object_id>/",
                self.admin_site.admin_view(self.get_export_file_view),
                name="export_profiles",
            ),
            path(
                "mailing/<int:partner_program>/",
                self.admin_site.admin_view(self.mailing),
                name="partner_programs_mailing",
            ),
            path(
                "export-rates/<int:object_id>/",
                self.admin_site.admin_view(self.get_export_rates_view),
                name="partner_programs_export_rates",
            ),
        ]
        return program_material_urls(self.admin_site) + custom_urls + default_urls

    def mailing(self, request, partner_program):
        profiles = PartnerProgramUserProfile.objects.filter(
            partner_program=partner_program
        )
        users = [profile.user for profile in profiles if profile.user is not None]
        return MailingTemplateRender().render_template(request, None, users, None)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = dict(extra_context or {})
        if object_id and str(object_id).isdecimal():
            extra_context["object_id"] = int(object_id)
            program = self.get_object(request, str(object_id))
            if program and self.has_change_permission(request, program):
                extra_context["program_attention_url"] = reverse(
                    "admin:program_attention", args=[program.pk]
                )
            if program and self.can_manage_certificates(request, program):
                extra_context["program_certificates_url"] = reverse(
                    "admin:partner_programs_partnerprogram_certificate_settings",
                    args=[program.pk],
                )
            if program and is_evaluation_manager(request.user, program):
                extra_context["show_program_evaluation"] = True
                extra_context["program_project_fields_url"] = reverse(
                    ADMIN_PROJECT_FIELDS, args=[program.pk]
                )
                extra_context["program_launch_url"] = reverse(
                    "admin:partner_programs_partnerprogram_launch", args=[program.pk]
                )
                extra_context["show_program_mailing"] = not request.user.groups.filter(
                    name=SCOPED_ADMIN_GROUP
                ).exists()
                if self.has_change_permission(request, program):
                    extra_context["program_guides_url"] = reverse(GUIDES_ADMIN_URL, args=[program.pk])
                    extra_context["program_registration_url"] = reverse(
                        "admin:partner_programs_partnerprogram_registration",
                        args=[program.pk],
                    )
                    extra_context["program_materials_url"] = reverse(
                        ADMIN_MATERIALS, args=[program.pk]
                    )
                    extra_context["program_organizers_url"] = reverse(
                        ORGANIZERS_ADMIN_URL, args=[program.pk]
                    )
            if program_projects_for_admin(request.user).filter(pk=object_id).exists():
                extra_context["program_projects_url"] = reverse("admin:program_projects_page", args=[object_id])
            if can_administer_registrations(request.user) and registration_programs_for(
                request.user
            ).filter(pk=object_id).exists():
                participants_url = reverse(
                    "admin:partner_programs_partnerprogramuserprofile_changelist"
                )
                extra_context["program_participants_url"] = (
                    f"{participants_url}?partner_program__id__exact={int(object_id)}"
                )

        return super().changeform_view(request, object_id, form_url, extra_context)

    def get_export_file_view(self, request, object_id):
        program = get_export_program(request.user, object_id, ADMIN_SOURCE)
        return self.get_export_file(program)

    def get_export_file(self, partner_program: PartnerProgram):
        rows = participant_export_rows(partner_program.pk, source=ADMIN_SOURCE)
        binary_data = export_admin_participant_workbook(partner_program, rows, include_answers=False)
        file_name = (
            f"{partner_program.name} {timezone.now().strftime('%d-%m-%Y %H:%M:%S')}"
        )
        return build_xlsx_download_response(binary_data, base_name=file_name)

    def get_export_rates_view(self, request, object_id):
        rates_data_to_write: list[dict] = self._get_prepared_rates_data_for_export(
            object_id
        )

        xlsx_file_writer = XlsxFileToExport()
        xlsx_file_writer.write_data_to_xlsx(rates_data_to_write)
        binary_data_to_export: bytes = xlsx_file_writer.get_binary_data_from_self_file()
        xlsx_file_writer.clear_buffer()

        program_name = PartnerProgram.objects.get(pk=object_id).name
        date_suffix = timezone.now().strftime("%d.%m.%y")
        base_name = f"scores - {program_name or 'program'} - {date_suffix}"
        return build_xlsx_download_response(binary_data_to_export, base_name=base_name)

    def _get_prepared_rates_data_for_export(self, program_id: int) -> list[dict]:
        """
        Готовит данные для выгрузки оценок проектов.
        Порядок колонок: название проекта → фамилия эксперта → доп. поля программы →
        критерии → комментарий.
        Если у проекта несколько экспертов, на каждый проект-эксперт создаётся отдельная строка.
        """
        return prepare_project_scores_export_data(program_id)


@admin.register(PartnerProgramUserProfile)
class PartnerProgramUserProfileAdmin(RegistrationRemovalAdminMixin, admin.ModelAdmin):
    actions = ("preview_registration_removal",)
    list_display = (
        "id",
        "participant_name",
        "participant_email",
        "partner_program",
        "registered_at",
    )
    list_display_links = (
        "id",
        "participant_name",
        "partner_program",
        "registered_at",
    )
    list_filter = ("partner_program",)
    raw_id_fields = (
        "user",
        "project",
        "partner_program",
    )
    search_fields = ("user__first_name", "user__last_name", "user__email")
    search_help_text = "Поиск по имени или почте участника."
    date_hierarchy = "datetime_created"
    ordering = ("-datetime_created", "-pk")

    def get_queryset(self, request):
        return (
            registration_queryset()
            .filter(partner_program__in=registration_programs_for(request.user))
            .select_related("partner_program")
            .defer("partner_program_data", "partner_program__data_schema")
            .order_by(*self.get_ordering(request))
        )

    def get_search_results(self, request, queryset, search_term):
        search = search_term.strip()
        matches = search_registrations(queryset, search)
        if search:
            matches |= queryset.filter(partner_program_data__icontains=search)
        return matches, False

    def get_readonly_fields(self, request, obj=None):
        return ("registration_answers",) if obj is not None else ()

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        if obj is None:
            return fields
        fields = [field for field in fields if field != "registration_answers"]
        if "partner_program_data" in fields:
            index = fields.index("partner_program_data")
            if not self.has_change_permission(request, obj):
                fields.pop(index)
            fields.insert(index, "registration_answers")
        else:
            fields.append("registration_answers")
        return fields

    def get_form(self, request, obj=None, **kwargs):
        """`partner_program` field is optional in admin panel (bc is nullable)."""
        form = super().get_form(request, obj, **kwargs)
        if "project" in form.base_fields:
            form.base_fields["project"].required = False
        if request.user.groups.filter(name=SCOPED_ADMIN_GROUP).exists():
            program_field = form.base_fields.get("partner_program")
            if program_field is not None:
                program_field.queryset = registration_programs_for(request.user)
        return form

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "partner_program_data":
            kwargs["label"] = "Исходные данные анкеты"
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    @admin.display(description="Участник", ordering="user__first_name")
    def participant_name(self, obj):
        return registration_participant_name(obj)

    @admin.display(description="Почта", ordering="user__email", empty_value="—")
    def participant_email(self, obj):
        return obj.user.email if obj.user_id else None

    @admin.display(description="Дата регистрации", ordering="datetime_created")
    def registered_at(self, obj):
        return obj.datetime_created

    @admin.display(description="Ответы анкеты")
    def registration_answers(self, obj):
        return render_to_string(
            "partner_programs/admin/participant_answers.html",
            {"answers": registration_answer_rows(obj)},
        )


@admin.register(PartnerProgramMaterial)
class PartnerProgramMaterialAdmin(ProgramMaterialAdminMixin, admin.ModelAdmin):
    list_display = ("title", "program", "short_url", "has_file", "datetime_created")
    list_filter = ("program",)
    search_fields = ("title", "program__name")

    readonly_fields = ("datetime_created", "datetime_updated")

    def short_url(self, obj):
        return obj.url[:60] if obj.url else "—"

    short_url.short_description = "Ссылка"

    def has_file(self, obj):
        return bool(obj.file)

    has_file.boolean = True
    has_file.short_description = "Файл"


class PartnerProgramFieldValueInline(admin.TabularInline):
    model = PartnerProgramFieldValue
    formset = ProgramFieldValueInlineFormSet
    extra = 0
    autocomplete_fields = ("field",)
    readonly_fields = ("get_display_value",)

    def get_display_value(self, obj):
        return obj.value_text or "-"

    get_display_value.short_description = "Значение"


@admin.register(PartnerProgramProject)
class PartnerProgramProjectAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "project",
        "partner_program",
        "datetime_created",
        "submitted",
        "datetime_submitted",
    )
    list_filter = ("partner_program",)
    search_fields = ("project__name", "partner_program__name")
    inlines = [PartnerProgramFieldValueInline]
    autocomplete_fields = ("project", "partner_program")
    protected_fields = ("project", "partner_program", "submitted")
    protected_deletion = Q(is_application_copy=True) | FROZEN_SUBMISSION
    detach_message = "Для зафиксированных заявок используйте действие исключения проекта из программы."

    def _link_queryset(self, obj):
        return PartnerProgramProject.objects.filter(pk=obj.pk)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj is not None and obj.is_application_copy:
            return (*fields, *self.protected_fields, "datetime_submitted")
        if obj is not None and self._link_queryset(obj).filter(FROZEN_SUBMISSION).exists():
            return (*fields, *self.protected_fields)
        return fields

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or not obj.is_application_copy or not is_frozen_submission(obj.project)
        )

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or not self._link_queryset(obj).filter(self.protected_deletion).exists()
        )

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        if change:
            queryset = self._link_queryset(obj)
            project_id = queryset.values_list("project_id", flat=True).get()
            project = Project.objects.select_for_update(no_key=True).get(pk=project_id)
            persisted = queryset.get()
            if persisted.project_id != project_id:
                raise PermissionDenied("Проект связи изменился. Обновите страницу.")
            if persisted.is_application_copy and is_frozen_submission(project):
                raise PermissionDenied(FROZEN_SUBMISSION_MESSAGE)
            if queryset.filter(FROZEN_SUBMISSION).exists() and (
                obj.project_id,
                obj.partner_program_id,
                obj.submitted,
            ) != (
                persisted.project_id,
                persisted.partner_program_id,
                persisted.submitted,
            ):
                raise PermissionDenied(FROZEN_SUBMISSION_MESSAGE)
        super().save_model(request, obj, form, change)

    def _require_direct_deletion_allowed(self, queryset):
        project_ids = set(queryset.values_list("project_id", flat=True))
        list(
            Project.objects.select_for_update(no_key=True).filter(pk__in=project_ids).order_by("pk")
        )
        if queryset.filter(self.protected_deletion).exists():
            raise PermissionDenied(self.detach_message)

    @transaction.atomic
    def delete_model(self, request, obj):
        self._require_direct_deletion_allowed(self._link_queryset(obj))
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        self._require_direct_deletion_allowed(queryset)
        super().delete_queryset(request, queryset)


@admin.register(PartnerProgramField)
class PartnerProgramFieldAdmin(admin.ModelAdmin):
    form = NonCaseFieldAdminForm

    @transaction.atomic
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST" and object_id and str(object_id).isdecimal():
            self.get_queryset(request).select_for_update().filter(pk=object_id).first()
        return super().changeform_view(request, object_id, form_url, extra_context)

    @transaction.atomic
    def delete_view(self, request, object_id, extra_context=None):
        if request.method == "POST" and str(object_id).isdecimal():
            self.get_queryset(request).select_for_update().filter(pk=object_id).first()
        return super().delete_view(request, object_id, extra_context)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if "delete_selected" in actions:
            original, name, description = actions["delete_selected"]

            @transaction.atomic
            def delete_selected(model_admin, request, queryset):
                list(queryset.select_for_update().order_by("pk"))
                return original(model_admin, request, queryset)

            actions["delete_selected"] = (delete_selected, name, description)
        return actions

    def has_change_permission(self, request, obj=None):
        return (
            (obj is None or obj.name != PROGRAM_CASE_FIELD_NAME)
            and super().has_change_permission(request, obj)
        )

    def has_delete_permission(self, request, obj=None):
        return (
            (obj is None or obj.name != PROGRAM_CASE_FIELD_NAME)
            and super().has_delete_permission(request, obj)
        )

    def get_deleted_objects(self, objs, request):
        """Use Django's standard protected deletion UI for single and bulk actions."""
        deleted, counts, permissions_needed, protected = super().get_deleted_objects(
            objs, request
        )
        for obj in objs:
            if case_field_has_values(obj):
                protected.append(f"Используемое поле кейса: {obj}")
            elif project_field_has_answers(obj):
                protected.append(f"Поле проекта с ответами: {obj}")
        return deleted, counts, permissions_needed, protected

    list_display = (
        "id",
        "partner_program",
        "name",
        "label",
        "field_type",
        "is_required",
        "show_filter",
    )
    list_filter = ("partner_program",)
    search_fields = ("name", "label", "help_text")
