from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from partner_programs.models import (
    PartnerProgram,
    PartnerProgramFieldValue,
    PartnerProgramProject,
    PartnerProgramUserProfile,
)
from partner_programs.services.case_fields import (
    get_program_case_field,
    validate_case_value,
)
from projects import team_policy
from projects.models import Collaborator, Project

User = get_user_model()


class ProgramProjectAlreadyApplied(Exception):
    def __init__(self, program_link: PartnerProgramProject):
        self.program_link = program_link
        super().__init__("Проект уже подан в эту программу.")


@dataclass(frozen=True)
class ProgramProjectApplicationResult:
    project: Project
    program_link: PartnerProgramProject


def project_application_sources(queryset):
    unavailable_links = PartnerProgramProject.objects.filter(
        Q(is_application_copy=True) | team_policy.FROZEN_SUBMISSION
    )
    return queryset.exclude(pk__in=unavailable_links.values("project_id"))


def copy_project(source, *, leader, collaborators):
    copy = Project.objects.create(
        name=source.name,
        description=source.description,
        region=source.region,
        hidden_score=source.hidden_score,
        actuality=source.actuality,
        target_audience=source.target_audience,
        trl=source.trl,
        implementation_deadline=source.implementation_deadline,
        problem=source.problem,
        industry_id=source.industry_id,
        presentation_address=source.presentation_address,
        image_address=source.image_address,
        leader=leader,
        draft=True,
        is_public=False,
        is_company=source.is_company,
        cover_image_address=source.cover_image_address,
        cover_id=source.cover_id,
    )
    members = []
    for member in collaborators:
        if member.user_id == leader.pk:
            Collaborator.objects.filter(user=leader, project=copy).update(
                role=member.role, specialization=member.specialization
            )
        else:
            members.append(
                Collaborator(
                    user_id=member.user_id,
                    project=copy,
                    role=member.role,
                    specialization=member.specialization,
                )
            )
    Collaborator.objects.bulk_create(members)
    return copy


def require_can_apply_project_to_program(
    *,
    program: PartnerProgram,
    user: User,
) -> None:
    if program.solution_storage_mode == "solution":
        raise ValidationError("Для этой программы подайте отдельную заявку.")
    if not program.is_project_submission_open():
        raise ValidationError("Срок подачи проектов в программу завершён.")

    if program.is_manager(user):
        return

    if not PartnerProgramUserProfile.objects.filter(
        user=user,
        partner_program=program,
    ).exists():
        raise PermissionDenied("Подача проекта доступна только участникам программы.")


def _validate_unique_program_fields(values_data: list[dict]) -> None:
    seen_field_ids: set[int] = set()
    duplicate_ids: set[int] = set()
    for item in values_data:
        field_id = item["field"].id
        if field_id in seen_field_ids:
            duplicate_ids.add(field_id)
        seen_field_ids.add(field_id)
    if duplicate_ids:
        raise ValidationError(
            {
                "program_field_values": f"Есть повторяющиеся field_id: {sorted(duplicate_ids)}"
            }
        )


def _current_application(program, user):
    return (
        PartnerProgramProject.objects.filter(partner_program=program, project__leader=user)
        .order_by("pk")
        .first()
    )


def _attach_project(program, project, source):
    is_copy = project.pk != source.pk
    link = PartnerProgramProject.objects.create(
        partner_program=program,
        project=project,
        source_project=source if is_copy else None,
        is_application_copy=True if is_copy else None,
    )
    PartnerProgramUserProfile.objects.filter(
        user_id=project.leader_id, partner_program=program
    ).update(project=project)
    return link


@transaction.atomic
def assign_existing_project(*, project_id, program_id, user):
    """Reuse the participant's application even when two tabs submit together."""
    source = (
        Project.objects.select_for_update(no_key=True)
        .filter(pk=project_id, leader=user)
        .first()
    )
    if source is None:
        raise ValidationError(
            {"error": "Выберите исходный проект, которым вы руководите."}
        )
    program = get_object_or_404(PartnerProgram.objects.select_for_update(), pk=program_id)
    require_can_apply_project_to_program(program=program, user=user)
    if program.datetime_finished is None or program.datetime_finished < timezone.now():
        raise ValidationError({"partner_program_id": "Нельзя выбрать завершённую программу."})

    existing = _current_application(program, user)
    if existing is not None:
        return existing, False
    if not project_application_sources(Project.objects.filter(pk=source.pk)).exists():
        raise ValidationError("Выберите исходный проект.")
    if program.program_projects.filter(project__name=source.name).exists():
        raise ValidationError({"detail": "В этой программе уже есть проект с таким названием."})

    collaborators = list(source.collaborator_set.all())
    if program.is_competitive:
        members = {user.pk, *(member.user_id for member in collaborators)}
        team_policy.validate_program_users(program, project_id=None, user_ids=members, lock=True)
        team_policy.validate_max_size(program, members)
    project = copy_project(source, leader=user, collaborators=collaborators)
    return _attach_project(program, project, source), True


@transaction.atomic
def apply_project_to_program(
    *,
    program: PartnerProgram,
    user: User,
    data,
    serializer_class,
) -> ProgramProjectApplicationResult:
    program = PartnerProgram.objects.select_for_update().get(pk=program.pk)
    require_can_apply_project_to_program(program=program, user=user)

    existing_link = _current_application(program, user)
    if existing_link:
        raise ProgramProjectAlreadyApplied(existing_link)
    if program.is_competitive:
        team_policy.validate_program_users(
            program, project_id=None, user_ids={user.pk}, lock=True
        )

    list(program.fields.select_for_update().order_by("pk"))
    serializer = serializer_class(
        data=data, context={"program": program, "allow_incomplete": True}
    )
    serializer.is_valid(raise_exception=True)
    validated_data = serializer.validated_data

    project_data = validated_data["project"]
    values_data = validated_data.get("program_field_values") or []

    _validate_unique_program_fields(values_data)

    # An empty draft can omit a case. Validate any explicit case selection.
    case_field = get_program_case_field(program, for_update=True)
    if case_field is not None:
        for item in values_data:
            if item["field"].pk == case_field.pk and item.get("value_text"):
                try:
                    validate_case_value(case_field, item["value_text"])
                except DjangoValidationError as error:
                    raise ValidationError({"program_field_values": error.messages})
    source = Project.objects.create(leader=user, draft=True, is_public=False, **project_data)
    project = (
        copy_project(source, leader=user, collaborators=source.collaborator_set.all())
        if program.is_competitive
        else source
    )
    program_link = _attach_project(program, project, source)

    PartnerProgramFieldValue.objects.bulk_create(
        [
            PartnerProgramFieldValue(
                program_project=program_link,
                field=item["field"],
                value_text=item["value_text"],
            )
            for item in values_data
            if item.get("value_text")
        ]
    )

    return ProgramProjectApplicationResult(project=project, program_link=program_link)
