"""Read existing program registrations and their stored questionnaire answers."""

import json
from datetime import datetime, time
from zoneinfo import ZoneInfo

from django.db.models import F, Q, Value
from django.db.models.functions import Coalesce, Concat, NullIf, Trim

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


def with_participant_region(registrations):
    return registrations.annotate(
        participant_region=Coalesce(
            NullIf(Trim("registration_region"), Value("")),
            NullIf(Trim("user__city"), Value("")),
            NullIf(Trim("user__region"), Value("")),
            Value(""),
        )
    )


def participant_region_options(registrations):
    return list(
        registrations.exclude(participant_region="")
        .order_by("participant_region")
        .values_list("participant_region", flat=True)
        .distinct()
    )


def filter_participant_rows(registrations, query, *, default_order=("-datetime_created", "-pk")):
    registrations = search_registrations(registrations, query.get("search", ""))
    region_scope = query.get("region_scope")
    if region_scope == "selected":
        registrations = registrations.filter(participant_region=query["region"])
    elif region_scope == "without_region":
        registrations = registrations.filter(participant_region="")

    activity = query.get("activity")
    if activity == "active":
        registrations = registrations.filter(user__last_activity__isnull=False)
    elif activity in ("inactive", "never"):
        registrations = registrations.filter(user__last_activity__isnull=True)
    elif activity == "period":
        zone = ZoneInfo("Europe/Moscow")
        if start := query.get("activity_from"):
            registrations = registrations.filter(
                user__last_activity__gte=datetime.combine(start, time.min, zone)
            )
        if end := query.get("activity_to"):
            registrations = registrations.filter(
                user__last_activity__lte=datetime.combine(end, time.max, zone)
            )

    order = query.get("order")
    if order == "activity_asc":
        return registrations.order_by(F("user__last_activity").asc(nulls_first=True), "pk")
    if order == "activity_desc":
        return registrations.order_by(F("user__last_activity").desc(nulls_last=True), "pk")
    if order == "registration":
        return registrations.order_by("datetime_created", "pk")
    return registrations.order_by(*default_order)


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


def has_registration_answers(registration):
    answers = registration.partner_program_data
    if not isinstance(answers, dict):
        return answers is not None
    return any(visible_registration_answer_key(key) for key in answers)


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
