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


def visible_registration_answer_key(key):
    normalized_key = "".join(char for char in key.casefold() if char.isalnum())
    return normalized_key not in ACCOUNT_SECRET_KEYS


def registration_question_labels(schema):
    if not isinstance(schema, dict):
        return {}
    return {
        key: field["name"]
        for key, field in schema.items()
        if visible_registration_answer_key(key)
        and isinstance(field, dict)
        and isinstance(field.get("name"), str)
        and field["name"].strip()
    }


def registration_answer_rows(registration, *, labels=None):
    answers = registration.partner_program_data
    if not isinstance(answers, dict):
        if answers is None:
            return []
        return [{"key": None, "label": None, "text": _answer_text(answers)}]

    if labels is None:
        labels = registration_question_labels(registration.partner_program.data_schema)
    snapshot = getattr(registration, "registration_schema", None)
    if snapshot:
        labels = {
            field["id"]: field["label"]
            for field in snapshot.get("fields", [])
        }
    return [
        {"key": key, "label": labels.get(key), "text": _answer_text(value)}
        for key, value in answers.items()
        if visible_registration_answer_key(key)
    ]
