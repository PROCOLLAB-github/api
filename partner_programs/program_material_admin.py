from functools import partial

from django import forms
from django.contrib import messages
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.admin.utils import unquote
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path
from django.utils.translation import override
from django.views.decorators.http import require_http_methods, require_safe
from requests import RequestException
from rest_framework.exceptions import PermissionDenied as ApiPermissionDenied

from files.exceptions import SelectelUploadError
from partner_programs.services import program_materials as materials


ADMIN_MATERIALS = "admin:program_materials"
ADMIN_MATERIAL = "admin:program_material"
ADMIN_MATERIAL_DELETE = "admin:program_material_delete"


class MaterialAdminForm(forms.Form):
    title = forms.CharField(label="Название материала", max_length=255)
    url = forms.CharField(
        label="Ссылка на материал", max_length=200, required=False, widget=forms.URLInput
    )
    file = forms.CharField(
        label="Ссылка на уже загруженный файл",
        max_length=200,
        required=False,
        widget=forms.URLInput,
    )
    upload = forms.FileField(
        label="Загрузить файл",
        required=False,
        help_text="Укажите один источник. Для новой загрузки очистите поля ссылок.",
    )
    expected_updated_at = forms.DateTimeField(widget=forms.HiddenInput, required=False)


class MaterialDeleteForm(forms.Form):
    expected_updated_at = forms.DateTimeField(widget=forms.HiddenInput)


class MaterialProgramForm(forms.Form):
    program = forms.ModelChoiceField(label="Программа", queryset=None)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["program"].queryset = materials.manageable_programs(user).order_by(
            "name", "pk"
        )


class ProgramMaterialAdminMixin:
    actions = None

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("partner_programs.change_partnerprogram") and (
            obj is None
            or materials.manageable_programs(request.user)
            .filter(pk=obj.program_id)
            .exists()
        )

    def has_add_permission(self, request):
        return request.user.has_perm("partner_programs.change_partnerprogram")

    def has_change_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(program__in=materials.manageable_programs(request.user))
            .select_related("program", "file")
        )

    def add_view(self, request, form_url="", extra_context=None):
        if not self.has_add_permission(request):
            raise PermissionDenied
        with override("ru"):
            data = request.POST if request.method == "POST" else None
            form = MaterialProgramForm(data, user=request.user)
            if request.method == "POST" and form.is_valid():
                return redirect(
                    "admin:program_material_add", form.cleaned_data["program"].pk
                )
            return render(
                request,
                "partner_programs/admin/program_material_pick.html",
                {
                    **self.admin_site.each_context(request),
                    "title": "Добавить материал",
                    "form": form,
                },
            )

    def _material_redirect(self, request, object_id, route):
        pk = unquote(object_id)
        if not pk.isdecimal():
            raise Http404
        material = get_object_or_404(self.get_queryset(request), pk=int(pk))
        if not self.has_view_permission(request, material):
            raise PermissionDenied
        return redirect(route, material.program_id, material.pk)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        return self._material_redirect(request, object_id, ADMIN_MATERIAL)

    def delete_view(self, request, object_id, extra_context=None):
        return self._material_redirect(request, object_id, ADMIN_MATERIAL_DELETE)


def _admin_program(request, program_id):
    if not request.user.has_perm("partner_programs.change_partnerprogram"):
        raise PermissionDenied
    return get_object_or_404(materials.manageable_programs(request.user), pk=program_id)


def _render(request, admin_site, program, **context):
    return render(
        request,
        "partner_programs/admin/program_materials.html",
        {**admin_site.each_context(request), "program": program, **context},
        status=context.get("status", 200),
    )


def _log_change(request, material, action):
    LogEntry.objects.log_action(
        user_id=request.user.pk,
        content_type_id=ContentType.objects.get_for_model(material).pk,
        object_id=material.pk,
        object_repr=str(material),
        action_flag=action,
    )


@require_safe
def program_materials_page(request, program_id, *, admin_site):
    with override("ru"):
        program = _admin_program(request, program_id)
        return _render(
            request,
            admin_site,
            program,
            title="Материалы программы",
            materials=materials.material_rows(program.pk),
        )


@require_http_methods(["GET", "HEAD", "POST"])
def program_material_edit(request, program_id, material_id=None, *, admin_site):
    with override("ru"):
        program = _admin_program(request, program_id)
        material = None
        initial = {}
        if material_id is not None:
            material = get_object_or_404(
                materials.material_rows(program.pk), pk=material_id
            )
            initial = {
                **materials.material_data(material),
                "file": material.file_id,
                "expected_updated_at": material.datetime_updated.isoformat(),
            }
        data = request.POST if request.method == "POST" else None
        form = MaterialAdminForm(
            data, request.FILES if data is not None else None, initial=initial
        )
        form.fields["expected_updated_at"].required = material is not None
        status = 200
        if request.method == "POST":
            status = 400
            if form.is_valid():
                try:
                    with transaction.atomic():
                        saved_material = materials.save_material(
                            program.pk,
                            request.user,
                            form.cleaned_data,
                            material_id,
                            upload=form.cleaned_data["upload"],
                        )
                        _log_change(
                            request,
                            saved_material,
                            ADDITION if material is None else CHANGE,
                        )
                except ApiPermissionDenied as error:
                    raise PermissionDenied(
                        "Нет доступа к материалам этой программы."
                    ) from error
                except ValidationError as error:
                    form.add_error(None, error)
                    if getattr(error, "code", None) == "stale_material":
                        status = 409
                except (SelectelUploadError, RequestException):
                    form.add_error(
                        "upload", "Не удалось загрузить файл. Выберите его и повторите."
                    )
                else:
                    messages.success(request, "Материал сохранён.")
                    return redirect(ADMIN_MATERIALS, program.pk)
        return _render(
            request,
            admin_site,
            program,
            title="Изменить материал" if material else "Добавить материал",
            form=form,
            status=status,
        )


@require_http_methods(["GET", "HEAD", "POST"])
def program_material_delete(request, program_id, material_id, *, admin_site):
    with override("ru"):
        program = _admin_program(request, program_id)
        material = get_object_or_404(materials.material_rows(program.pk), pk=material_id)
        data = request.POST if request.method == "POST" else None
        form = MaterialDeleteForm(
            data, initial={"expected_updated_at": material.datetime_updated.isoformat()}
        )
        status = 200
        if request.method == "POST":
            status = 400
            if form.is_valid():
                try:
                    with transaction.atomic():
                        materials.delete_material(
                            program.pk,
                            request.user,
                            material.pk,
                            form.cleaned_data["expected_updated_at"],
                        )
                        _log_change(request, material, DELETION)
                except ApiPermissionDenied as error:
                    raise PermissionDenied(
                        "Нет доступа к материалам этой программы."
                    ) from error
                except ValidationError as error:
                    form.add_error(None, error)
                    status = 409
                else:
                    messages.success(request, "Материал удалён из программы.")
                    return redirect(ADMIN_MATERIALS, program.pk)
        return _render(
            request,
            admin_site,
            program,
            title="Удалить материал из программы",
            form=form,
            deleting=material,
            status=status,
        )


def program_material_urls(admin_site):
    return [
        path(
            route,
            admin_site.admin_view(partial(view, admin_site=admin_site)),
            name=name,
        )
        for route, view, name in (
            ("<int:program_id>/materials/", program_materials_page, "program_materials"),
            (
                "<int:program_id>/materials/add/",
                program_material_edit,
                "program_material_add",
            ),
            (
                "<int:program_id>/materials/<int:material_id>/",
                program_material_edit,
                "program_material",
            ),
            (
                "<int:program_id>/materials/<int:material_id>/delete/",
                program_material_delete,
                "program_material_delete",
            ),
        )
    ]
