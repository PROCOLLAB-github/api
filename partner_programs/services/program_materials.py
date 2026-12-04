from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.shortcuts import get_object_or_404

from files.models import UserFile
from files.service import store_user_file, uploads_cdn
from notifications.events import notify_program_material_published
from partner_programs.models import PartnerProgram, PartnerProgramMaterial
from partner_programs.services.program_launch import managed_program
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP


STALE_MATERIAL = "Материал изменился. Обновите список материалов и повторите действие."


def has_global_material_scope(user):
    return user.is_superuser or (
        user.is_staff
        and user.has_perm("partner_programs.change_partnerprogram")
        and not user.groups.filter(name=SCOPED_ADMIN_GROUP).exists()
    )


def manageable_programs(user):
    programs = PartnerProgram.objects.all()
    if not user.is_active:
        return programs.none()
    if has_global_material_scope(user):
        return programs
    return programs.filter(managers=user)


def checked_source(user, url, file_id, *, retained_file_id=None):
    if bool(url) == bool(file_id):
        raise ValidationError("Укажите один источник материала: ссылку или файл.")
    if url:
        URLValidator(schemes=["http", "https"], message="Укажите ссылку HTTP или HTTPS.")(
            url
        )
        return url, None

    files = UserFile.objects.all()
    if file_id != retained_file_id and not has_global_material_scope(user):
        files = files.filter(user=user)
    file = files.filter(pk=file_id).first()
    if file is None:
        raise ValidationError("Файл недоступен.")
    return file.link, file


def material_rows(program_id):
    return (
        PartnerProgramMaterial.objects.filter(program_id=program_id)
        .select_related("file")
        .order_by("pk")
    )


def locked_material(program_id, material_id):
    return get_object_or_404(
        PartnerProgramMaterial.objects.select_for_update(),
        program_id=program_id,
        pk=material_id,
    )


def check_revision(material, expected_updated_at):
    if material.datetime_updated != expected_updated_at:
        raise ValidationError(STALE_MATERIAL, code="stale_material")


def material_data(material):
    file = material.file
    return {
        "id": material.pk,
        "title": material.title,
        "url": material.url if file is None else None,
        "file": (
            {
                "id": file.pk,
                "link": file.link,
                "name": file.name,
                "extension": file.extension,
                "size": file.size,
            }
            if file
            else None
        ),
        "updated_at": material.datetime_updated,
    }


def announce_created_material(material, user):
    if not material.program.draft:
        notify_program_material_published(material, program=material.program, actor=user)


@transaction.atomic
def save_material(program_id, user, values, material_id=None, *, upload=None):
    program = managed_program(program_id, user, lock=True)
    material = PartnerProgramMaterial(program=program)
    if material_id is not None:
        material = locked_material(program.pk, material_id)
        check_revision(material, values["expected_updated_at"])
    source_url, source_file = values.get("url"), values.get("file")
    if upload is not None:
        if source_url or source_file:
            raise ValidationError("Для новой загрузки очистите поля ссылок.")
        file = store_user_file(uploads_cdn, upload, user)
        url = file.link
    else:
        url, file = checked_source(
            user, source_url, source_file, retained_file_id=material.file_id
        )
    material.title = values["title"]
    material.url = url
    material.file = file
    material.save()
    if material_id is None:
        announce_created_material(material, user)
    return material


@transaction.atomic
def delete_material(program_id, user, material_id, expected_updated_at):
    program = managed_program(program_id, user, lock=True)
    material = locked_material(program.pk, material_id)
    check_revision(material, expected_updated_at)
    material.delete()
