import reprlib

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.forms import ModelForm, FileField
from django.db.models import QuerySet

from files.service import CDN, SelectelSwiftStorage
from files.models import UserFile
from partner_programs.solution_files import used_by_submitted_solution
from projects.application_files import APPLICATION_FILE_IN_USE, used_by_competitive_project


def file_deletion_blocker(url):
    if used_by_submitted_solution(url):
        return "Файл используется в сохранённом решении."
    if used_by_competitive_project(url):
        return APPLICATION_FILE_IN_USE
    return None


class UserFileForm(ModelForm):
    file = FileField(required=True)

    class Meta:
        model = UserFile
        fields = "__all__"


@admin.register(UserFile)
class UserFileAdmin(admin.ModelAdmin):
    form = UserFileForm
    readonly_fields = ("detected_mime_type",)
    list_display = (
        "short_link",
        "filename",
        "user",
        "datetime_uploaded",
    )
    list_display_links = (
        "short_link",
        "filename",
        "user",
    )
    search_fields = (
        "link",
        "user__first_name",
        "user__last_name",
    )
    list_filter = (
        "user",
        "datetime_uploaded",
    )

    date_hierarchy = "datetime_uploaded"
    ordering = ("-datetime_uploaded",)

    cdn = CDN(storage=SelectelSwiftStorage())

    @admin.display(empty_value="Empty filename")
    def filename(self, obj):
        return obj.name

    @admin.display(empty_value="Empty link")
    def short_link(self, obj):
        return reprlib.repr(obj.link.lstrip("https://")).strip("'")

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        file_field_index = fieldsets[0][1]["fields"].index("file")
        if obj:
            # remove file field if file is already uploaded
            del fieldsets[0][1]["fields"][file_field_index]
        else:
            # remove other field
            fieldsets[0][1]["fields"] = ["file"]
        return fieldsets

    def save_model(self, request, obj, form, change):
        info = self.cdn.upload(request.FILES["file"], request.user, quality=100)
        obj.link = info.url
        obj.user = request.user
        obj.name = info.name
        obj.size = info.size
        obj.extension = info.extension
        obj.mime_type = info.mime_type
        obj.detected_mime_type = info.detected_mime_type
        super().save_model(request, obj, form, change)

    def get_deleted_objects(self, objs, request):
        deleted, counts, permissions_needed, protected = super().get_deleted_objects(objs, request)
        protected.extend(
            f"{obj} — {reason}" for obj in objs if (reason := file_deletion_blocker(obj.pk))
        )
        return deleted, counts, permissions_needed, protected

    @transaction.atomic
    def delete_model(self, request, obj):
        obj = UserFile.objects.select_for_update().get(pk=obj.pk)
        if reason := file_deletion_blocker(obj.pk):
            raise PermissionDenied(reason)
        self.cdn.delete(obj.link)
        obj.delete()

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        rows = list(queryset.select_for_update().order_by("pk"))
        for obj in rows:
            if reason := file_deletion_blocker(obj.pk):
                raise PermissionDenied(reason)
        for obj in rows:
            self.cdn.delete(obj.link)
        queryset.delete()

    def get_queryset(self, request) -> QuerySet[UserFile]:
        qs = super().get_queryset(request)
        if request.user.groups.filter(name="Руководитель программы").exists():
            return qs.filter(user=request.user)
        return qs
