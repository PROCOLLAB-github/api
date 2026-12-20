from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction

from projects.models import (
    Achievement,
    Collaborator,
    Company,
    DefaultProjectAvatar,
    DefaultProjectCover,
    Project,
    ProjectCompany,
    ProjectGoal,
    ProjectLink,
    Resource,
)
from projects.team_policy import FROZEN_SUBMISSION_MESSAGE, is_frozen_submission


class ProjectContentAdminMixin:
    project_lookup = "project_id"

    def _project_for_object(self, obj):
        return obj.project

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or not is_frozen_submission(self._project_for_object(obj))
        )

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or not is_frozen_submission(self._project_for_object(obj))
        )

    def _lock_editable_projects(self, project_ids):
        projects = (
            Project.objects.select_for_update(no_key=True)
            .filter(pk__in=project_ids)
            .order_by("pk")
        )
        for project in projects:
            if is_frozen_submission(project):
                raise PermissionDenied(FROZEN_SUBMISSION_MESSAGE)

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        project_ids = {getattr(obj, self.project_lookup)}
        if change and self.project_lookup != "pk":
            previous = self.model.objects.filter(pk=obj.pk)
            project_id = previous.values_list(self.project_lookup, flat=True).get()
            project_ids.add(project_id)
            self._lock_editable_projects(project_ids)
            if not previous.filter(**{self.project_lookup: project_id}).exists():
                raise PermissionDenied("Проект записи изменился. Обновите страницу.")
        else:
            self._lock_editable_projects(project_ids)
        super().save_model(request, obj, form, change)

    @transaction.atomic
    def delete_model(self, request, obj):
        self._lock_editable_projects({getattr(obj, self.project_lookup)})
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        self._lock_editable_projects(set(queryset.values_list(self.project_lookup, flat=True)))
        super().delete_queryset(request, queryset)


class ProjectContentInlineMixin:
    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and (
            obj is None or not is_frozen_submission(obj)
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or not is_frozen_submission(obj)
        )

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or not is_frozen_submission(obj)
        )


class ProjectGoalInline(ProjectContentInlineMixin, admin.TabularInline):
    model = ProjectGoal
    extra = 0
    fields = ("title", "completion_date", "responsible", "is_done")
    show_change_link = True
    autocomplete_fields = ("responsible",)


class ProjectCompanyInline(ProjectContentInlineMixin, admin.TabularInline):
    model = ProjectCompany
    extra = 1
    autocomplete_fields = ("company", "decision_maker")
    fields = ("company", "contribution", "decision_maker")
    verbose_name = "Партнёр проекта"
    verbose_name_plural = "Партнёры проекта"


class ResourceInline(ProjectContentInlineMixin, admin.StackedInline):
    model = Resource
    extra = 0
    fields = ("type", "description", "partner_company")
    show_change_link = True
    verbose_name = "Ресурс"
    verbose_name_plural = "Ресурсы"

    def get_formset(self, request, obj=None, **kwargs):
        formset = super().get_formset(request, obj, **kwargs)
        partner_field = formset.form.base_fields.get("partner_company")
        if obj is not None and partner_field is not None:
            partner_field.queryset = obj.companies.all()
        return formset


class ProjectLeaderFilter(admin.SimpleListFilter):
    title = "Лидер"
    parameter_name = "leader"
    template = "admin/projects/leader_filter.html"

    def lookups(self, request, model_admin):
        return ()

    def has_output(self):
        return True

    def choices(self, changelist):
        yield {
            "params": [
                (name, value)
                for name, value in changelist.params.items()
                if name != self.parameter_name
            ],
            "reset_url": changelist.get_query_string({self.parameter_name: None}),
        }

    def queryset(self, request, queryset):
        value = (self.value() or "").strip()
        if not value:
            return queryset
        if value.isdecimal() and len(value) <= 19:
            leader_id = int(value)
            if leader_id <= 2**63 - 1:
                return queryset.filter(leader_id=leader_id)
        if "@" in value and len(value) <= 254 and "\x00" not in value:
            return queryset.filter(leader__email__iexact=value)
        return queryset.none()


@admin.register(Project)
class ProjectAdmin(ProjectContentAdminMixin, admin.ModelAdmin):
    project_lookup = "pk"

    def _project_for_object(self, obj):
        return obj

    list_display = (
        "id",
        "name",
        "draft",
        "is_public",
        "is_company",
        "trl",
        "target_audience",
        "implementation_deadline",
    )
    list_display_links = ("id", "name")
    search_fields = ("name",)
    list_filter = (ProjectLeaderFilter, "draft", "is_public", "is_company", "trl")

    fieldsets = (
        (
            "Основная информация",
            {
                "fields": (
                    "name",
                    "description",
                    "leader",
                    "industry",
                    "region",
                    "draft",
                    "is_public",
                    "is_company",
                )
            },
        ),
        (
            "Характеристики проекта",
            {
                "fields": (
                    "actuality",
                    "problem",
                    "target_audience",
                    "trl",
                    "implementation_deadline",
                )
            },
        ),
        (
            "Медиа и обложка",
            {
                "fields": (
                    "presentation_address",
                    "image_address",
                    "cover",
                    "cover_image_address",
                )
            },
        ),
        (
            "Служебные поля",
            {
                "fields": (
                    "hidden_score",
                    "datetime_created",
                    "datetime_updated",
                )
            },
        ),
    )
    readonly_fields = ("datetime_created", "datetime_updated")
    inlines = [ProjectGoalInline, ProjectCompanyInline, ResourceInline]


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "inn")
    list_display_links = ("id", "name")
    search_fields = ("name", "inn")
    list_filter = ()
    ordering = ("name",)
    readonly_fields = ()
    fieldsets = (
        (
            "Компания",
            {
                "fields": (
                    "name",
                    "inn",
                )
            },
        ),
    )


@admin.register(ProjectGoal)
class ProjectGoalAdmin(ProjectContentAdminMixin, admin.ModelAdmin):
    list_display = (
        "id",
        "title",
        "project",
        "completion_date",
        "responsible",
        "is_done",
    )
    list_filter = ("is_done", "completion_date", "project")
    search_fields = (
        "title",
        "project__name",
        "responsible__username",
        "responsible__email",
    )
    list_select_related = ("project", "responsible")
    autocomplete_fields = ("project", "responsible")


@admin.register(Achievement)
class AchievementAdmin(ProjectContentAdminMixin, admin.ModelAdmin):
    list_display = ("id", "title", "status", "project")


@admin.register(ProjectLink)
class ProjectLinkAdmin(ProjectContentAdminMixin, admin.ModelAdmin):
    list_display = ("id", "link", "project")
    list_display_links = ("id", "link", "project")


@admin.register(Collaborator)
class CollaboratorAdmin(ProjectContentAdminMixin, admin.ModelAdmin):
    @transaction.atomic
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST":
            from projects.team_policy import lock_legacy_project_admission_programs

            project_id = request.POST.get("project", "")
            if project_id.isdecimal() and len(project_id) <= 19:
                number = int(project_id)
                if 0 < number < 2**63:
                    lock_legacy_project_admission_programs(number)
        return super().changeform_view(request, object_id, form_url, extra_context)

    list_display = (
        "id",
        "user",
        "project",
        "role",
        "datetime_created",
        "datetime_updated",
    )
    list_display_links = ("id", "user", "project")


@admin.register(DefaultProjectCover)
class DefaultProjectCoverAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "image",
        "datetime_created",
        "datetime_updated",
    )
    list_display_links = (
        "id",
        "datetime_created",
        "datetime_updated",
    )


@admin.register(DefaultProjectAvatar)
class DefaultProjectAvatarAdmin(admin.ModelAdmin):
    list_display = ("id", "image", "datetime_created")
