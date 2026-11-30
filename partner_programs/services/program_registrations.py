"""Read existing program registrations and their stored questionnaire answers."""

import json

from django.db.models import Q, Value
from django.db.models.functions import Concat

from partner_programs.models import PartnerProgram, PartnerProgramUserProfile


SCOPED_ADMIN_GROUP = "Руководитель программы"
ACCOUNT_SECRET_KEYS = {
    "password", "password1", "password2", "passwordconfirm", "passwordconfirmation",
}


def can_administer_registrations(user):
    return (user.is_staff or user.is_superuser) and (
        user.has_perm("partner_programs.view_partnerprogramuserprofile")
        or user.has_perm("partner_programs.change_partnerprogramuserprofile")
    )


def registration_programs_for(user):
    programs = PartnerProgram.objects.all()
    if not user.is_authenticated or not user.is_active:
        return programs.none()
    if can_administer_registrations(user):
        if user.groups.filter(name=SCOPED_ADMIN_GROUP).exists():
            return programs.filter(Q(managers=user) | Q(experts__user=user)).distinct()
        return programs
    return programs.filter(managers=user)


def registration_queryset():
    return PartnerProgramUserProfile.objects.select_related("user")


def search_registrations(registrations, search):
    if not search:
        return registrations
    return registrations.alias(
        participant_name=Concat(
            "user__first_name", Value(" "), "user__last_name", Value(" "), "user__patronymic"
        ),
        participant_reversed_name=Concat(
            "user__last_name", Value(" "), "user__first_name", Value(" "), "user__patronymic"
        ),
    ).filter(
        Q(participant_name__icontains=search)
        | Q(participant_reversed_name__icontains=search)
        | Q(user__email__icontains=search)
    )


def registration_participant_name(registration):
    if registration.user_id is None:
        return "Аккаунт удалён"
    user = registration.user
    name = " ".join(
        part.strip() for part in (user.first_name, user.last_name, user.patronymic)
        if part and part.strip()
    )
    return name or "Без имени"


def _answer_text(value):
    if value is None or value == "" or value == []:
        return "—"
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, list) and all(isinstance(item, str) and item for item in value):
        return ", ".join(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def registration_answer_rows(registration):
    answers = registration.partner_program_data
    if not isinstance(answers, dict):
        if answers is None:
            return []
        return [{"key": None, "label": None, "text": _answer_text(answers)}]

    schema = registration.partner_program.data_schema
    labels = schema if isinstance(schema, dict) else {}
    rows = []
    for key, value in answers.items():
        normalized_key = "".join(char for char in key.casefold() if char.isalnum())
        if normalized_key in ACCOUNT_SECRET_KEYS:
            continue
        field = labels.get(key)
        label = field.get("name") if isinstance(field, dict) else None
        rows.append({
            "key": key,
            "label": label if isinstance(label, str) and label.strip() else None,
            "text": _answer_text(value),
        })
    return rows
