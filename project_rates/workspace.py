"""Program-scoped expert workspace. All organizer writes share the scoring lock."""

import hashlib
import json
import secrets
from collections import Counter, defaultdict
from datetime import timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.functions import Lower
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from partner_programs.models import PartnerProgram, PartnerProgramProject
from partner_programs.services.case_fields import get_program_case_field
from partner_programs.services.evaluation_access import managed_program, person_name
from partner_programs.services.project_assignment_analytics import (
    annotated_assignment_queryset,
)
from partner_programs.services.project_case_analytics import project_case_links
from project_rates.assignment_progress import completed_assignment_ids
from project_rates.models import (
    ExpertCaseScope,
    ExpertInvitation,
    ProjectExpertAssignment,
    ProjectScore,
)
from project_rates.program_experts import evaluation_programs, program_experts
from project_rates.project_scoring import scoring_eligible_links, submission_eligible_links
from projects.models import Collaborator
from users.models import CustomUser, Expert


class WorkspaceConflict(APIException):
    status_code = 409

    def __init__(self, code, detail):
        super().__init__({"code": code, "detail": detail})


class InvitationGone(APIException):
    status_code = 410
    default_detail = (
        "Приглашение истекло или отозвано. Попросите организатора отправить новое."
    )


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def target(program):
    """Display target, with a default for workspace progress counters."""
    return program.required_evaluators or program.max_project_rates or 1


def expert_rows(program):
    return list(program_experts(program.pk).select_related("user").order_by("pk"))


def assignment_snapshot(program, *, exclude_drafts=False):
    assignments = annotated_assignment_queryset(program.pk)
    if exclude_drafts:
        assignments = assignments.filter(project__draft=False)
    completed = completed_assignment_ids(assignments)
    rows = list(assignments.select_related("expert__user", "project"))
    for assignment in rows:
        assignment.is_completed = assignment.pk in completed
    return rows


def revision(program):
    """Includes team, membership, submission and score changes invalidating a plan."""
    if program.solution_storage_mode == "solution":
        from project_rates.solution_assignments import revision as solution_revision

        return solution_revision(program)
    data = [
        program.pk,
        program.required_evaluators,
        program.max_project_rates,
        program.is_distributed_evaluation,
        program.is_competitive,
        list(
            program_experts(program.pk, active_only=False)
            .order_by("pk")
            .values_list("pk", "user__is_active", "is_organizer")
        ),
        list(
            program.project_expert_assignments.order_by("pk").values_list(
                "pk", "project_id", "expert_id"
            )
        ),
        list(
            PartnerProgramProject.objects.filter(partner_program=program)
            .order_by("pk")
            .values_list(
                "project_id", "submitted", "project__leader_id", "project__draft"
            )
        ),
        list(
            Collaborator.objects.filter(
                project_id__in=PartnerProgramProject.objects.filter(
                    partner_program=program
                ).values("project_id")
            )
            .order_by("pk")
            .values_list("project_id", "user_id")
        ),
        list(
            ProjectScore.objects.filter(criteria__partner_program=program)
            .order_by("pk")
            .values_list("pk", "project_id", "user_id", "criteria_id", "value")
        ),
        list(program.criterias.order_by("pk").values_list("pk", "type")),
        list(
            program.expert_case_scopes.order_by("expert_id").values_list(
                "expert_id", "all_cases", "case_names"
            )
        ),
        list(program.fields.filter(name="case").values_list("pk", "options")),
        list(
            program.expert_invitations.order_by("pk").values_list(
                "pk", "status", "all_cases", "case_names", "token_digest"
            )
        ),
        list(
            project_case_links(program, field=get_program_case_field(program))
            .order_by("project_id")
            .values_list("project_id", "case_name")
        ),
    ]
    return digest(json.dumps(data, ensure_ascii=False, default=str))


def check_revision(program, expected):
    actual = revision(program)
    if expected != actual:
        raise WorkspaceConflict(
            "stale_assignments",
            "Данные изменились. Обновите список и проверьте изменения.",
        )
    return actual


def check_assignment_limit(program, additions, removals=()):
    """Preserve historical surplus and enforce any configured assignment cap."""
    limit = program.required_evaluators or program.max_project_rates
    if not limit:
        return
    present = set(
        program.project_expert_assignments.values_list("project_id", "expert_id")
    ) - set(removals)
    new = set(additions) - present
    counts = Counter(project_id for project_id, _ in present | new)
    if any(counts[project_id] > limit for project_id, _ in new):
        raise WorkspaceConflict(
            "expert_limit_reached",
            "Нельзя назначить больше экспертов, чем требуется оценок на проект. "
            "Для замены снимите назначение эксперта без оценки.",
        )


def invitation_data(invitation):
    expired = invitation.status == "pending" and invitation.expires_at <= timezone.now()
    return {
        "id": invitation.pk,
        "email": invitation.email,
        "status": "expired" if expired else invitation.status,
        "delivery_status": invitation.delivery_status,
        "expires_at": invitation.expires_at,
        "created_at": invitation.created_at,
    }


def expert_invitation_data(invitation):
    return {
        **invitation_data(invitation),
        "all_cases": invitation.all_cases,
        "case_names": invitation.case_names,
    }


def program_card(program):
    return {
        "id": program.pk,
        "name": program.name,
        "image_address": program.image_address,
        "image_framing": None,
        "datetime_evaluation_ends": program.datetime_evaluation_ends,
    }


def invited_account(accounts):
    # В legacy-базе регистр email мог породить неподтверждённый дубль аккаунта.
    # Принять приглашение может только активный пользователь; выбираем его,
    # если он единственный. Неоднозначные активные аккаунты не угадываем.
    active = [account for account in accounts if account.is_active]
    candidates = active or accounts
    return candidates[0] if len(candidates) == 1 else None


def evaluation_links(program):
    return list(
        submission_eligible_links(
            PartnerProgramProject.objects.filter(partner_program=program)
        )
        .select_related("project")
        .order_by("project_id")
    )


def unavailable_projects(links):
    return [
        {
            "project_id": link.project_id,
            "project_name": link.project.name,
            "reason": "draft",
        }
        for link in links
        if link.project.draft
    ]


def expert_roster(program, assignments=None):
    if assignments is None:
        if program.solution_storage_mode == "solution":
            from project_rates.solution_allocation import assignment_snapshot as solution_snapshot

            assignments = solution_snapshot(program)
        else:
            assignments = assignment_snapshot(program, exclude_drafts=True)
    if program.solution_storage_mode == "solution":
        counts = Counter(a["expert_id"] for a in assignments)
        completed = Counter(a["expert_id"] for a in assignments if a["is_completed"])
    else:
        counts = Counter(a.expert_id for a in assignments)
        completed = Counter(a.expert_id for a in assignments if a.is_completed)
    invitations = list(
        program.expert_invitations.exclude(status="accepted").order_by("pk")
    )
    users = defaultdict(list)
    for account in CustomUser.objects.annotate(invitation_email=Lower("email")).filter(
        invitation_email__in=[i.email.lower() for i in invitations]
    ):
        users[account.invitation_email].append(account)
    members = expert_rows(program)
    scopes = {s.expert_id: s for s in program.expert_case_scopes.all()}
    valid_cases = {None, *program_cases(program)}
    rows = [
        {
            "id": e.pk,
            "user_id": e.user_id,
            "name": person_name(e.user),
            "email": e.user.email,
            "avatar": e.user.avatar,
            "status": "joined",
            "is_organizer": e.is_organizer,
            "assigned": counts[e.pk],
            "completed": completed[e.pk],
            "remaining": counts[e.pk] - completed[e.pk],
            "all_cases": e.pk not in scopes or scopes[e.pk].all_cases,
            "case_names": [
                name for name in scopes[e.pk].case_names if name in valid_cases
            ]
            if e.pk in scopes
            else [],
        }
        for e in members
    ]
    joined_emails = (
        {
            email.lower()
            for email in program.experts.filter(user__is_active=True).values_list(
                "user__email", flat=True
            )
        }
        if invitations
        else set()
    )
    for invitation in invitations:
        if invitation.email.lower() in joined_emails:
            continue
        matches = users.get(invitation.email.lower(), [])
        user = invited_account(matches)
        rows.append(
            {
                **expert_invitation_data(invitation),
                "id": f"invite-{invitation.pk}",
                "invitation_id": invitation.pk,
                "name": person_name(user) if user else None,
                "avatar": user.avatar if user else None,
                "assigned": None,
                "completed": None,
                "remaining": None,
            }
        )
    return rows


def workspace_data(program):
    if program.solution_storage_mode == "solution":
        from project_rates import solution_allocation

        assignments = solution_allocation.assignment_snapshot(program)
        counts = solution_allocation.quota_preview(program, target(program))
        return {
            "revision": counts["revision"],
            "required_evaluators": target(program),
            "managed_evaluation": program.required_evaluators is not None,
            "submitted_projects": counts["submitted_solutions"],
            "unavailable_projects": [],
            "projects_missing_experts": counts["solutions_missing_experts"],
            "missing_assignments": counts["missing_assignments"],
            "ready_projects": counts["ready_after"],
            "experts": expert_roster(program, assignments),
            "cases": program_cases(program),
            "projects": [],
        }
    assignments = assignment_snapshot(program, exclude_drafts=True)
    rows = expert_roster(program, assignments)
    links = evaluation_links(program)
    eligible_projects = {link.project_id for link in links if not link.project.draft}
    per_project = Counter(a.project_id for a in assignments)
    complete_project = Counter(a.project_id for a in assignments if a.is_completed)
    return {
        "revision": revision(program),
        "required_evaluators": target(program),
        "managed_evaluation": program.required_evaluators is not None,
        "submitted_projects": len(eligible_projects),
        "unavailable_projects": unavailable_projects(links),
        "projects_missing_experts": sum(
            per_project[p] < target(program) for p in eligible_projects
        ),
        "missing_assignments": sum(
            max(0, target(program) - per_project[p]) for p in eligible_projects
        ),
        "ready_projects": sum(
            complete_project[p] >= target(program) for p in eligible_projects
        ),
        "experts": rows,
        "cases": program_cases(program),
        "projects": distribution_projects(program, assignments),
    }


def program_cases(program):
    field = get_program_case_field(program)
    return field.get_options_list() if field else []


def eligible(scope, case_name):
    return scope is None or scope.all_cases or case_name in scope.case_names


def validate_project_assignment(project, *, user_id, scope):
    if not eligible(scope, project["case_name"]):
        raise ValidationError("Эксперт не выбран для кейса этого проекта.")
    if user_id in {project["leader_id"], *project["team_user_ids"]}:
        raise ValidationError("Эксперт не может оценивать проект своей команды.")


def distribution_projects(program, assignments=None):
    assignments = assignment_snapshot(program) if assignments is None else assignments
    protected = set(
        ProjectScore.objects.filter(criteria__partner_program=program).values_list(
            "project_id", "user_id"
        )
    )
    teams = defaultdict(list)
    for pid, uid in Collaborator.objects.filter(
        project_id__in=PartnerProgramProject.objects.filter(
            partner_program=program
        ).values("project_id")
    ).values_list("project_id", "user_id"):
        teams[pid].append(uid)
    by_project = defaultdict(list)
    for assignment in assignments:
        by_project[assignment.project_id].append(
            {
                "expert_id": assignment.expert_id,
                "name": person_name(assignment.expert.user),
                "email": assignment.expert.user.email,
                "completed": bool(assignment.is_completed),
                "protected": (assignment.project_id, assignment.expert.user_id)
                in protected,
            }
        )
    links = project_case_links(program, field=get_program_case_field(program))
    return [
        {
            "id": link.project_id,
            "program_link_id": link.pk,
            "name": link.project.name,
            "case_name": link.case_name,
            "leader_id": link.project.leader_id,
            "team_user_ids": teams[link.project_id],
            "experts": by_project[link.project_id],
        }
        for link in scoring_eligible_links(links)
        .select_related("project")
        .order_by("project_id")
    ]


def validated_case_scope(program, data):
    names = data["case_names"]
    cases = set(program_cases(program))
    if any(name is not None and name not in cases for name in names):
        raise ValidationError("Выберите кейсы этой программы.")
    if not data["all_cases"] and not names:
        raise ValidationError("Выберите хотя бы один кейс или все кейсы.")
    return {
        "all_cases": data["all_cases"],
        "case_names": [] if data["all_cases"] else list(dict.fromkeys(names)),
    }


def plan_project_experts(program, data):
    ids, wanted = set(data["project_ids"]), set(data["expert_ids"])
    assignments = assignment_snapshot(program)
    projects = {p["id"]: p for p in distribution_projects(program, assignments)}
    experts = {e.pk: e for e in expert_rows(program)}
    existing = {(a.project_id, a.expert_id): a for a in assignments}
    unavailable = wanted - experts.keys()
    keep_historical = all((pid, eid) in existing for pid in ids for eid in unavailable)
    if not ids or ids - projects.keys() or not keep_historical:
        raise ValidationError(
            "Выберите доступные для оценки проекты и активных экспертов этой программы."
        )
    if len(ids) > 1 and len({projects[p]["case_name"] for p in ids}) > 1:
        raise ValidationError("Для массового назначения выберите проекты одного кейса.")
    if data["mode"] not in ("add", "replace"):
        raise ValidationError("Выберите добавление или замену экспертов.")
    replace = data["mode"] == "replace"
    if replace and len(ids) != 1:
        raise ValidationError("Замена состава доступна только для одного проекта.")
    scopes = {s.expert_id: s for s in program.expert_case_scopes.all()}
    additions, removals = [], []
    for project_id in ids:
        project = projects[project_id]
        for expert_id in wanted:
            if (project_id, expert_id) in existing:
                continue
            expert = experts[expert_id]
            validate_project_assignment(
                project, user_id=expert.user_id, scope=scopes.get(expert_id)
            )
            additions.append(
                ProjectExpertAssignment(
                    partner_program=program, project_id=project_id, expert_id=expert_id
                )
            )
        if replace:
            for (pid, eid), assignment in existing.items():
                if pid == project_id and eid not in wanted:
                    if assignment.has_scores():
                        raise WorkspaceConflict(
                            "scores_protected",
                            "Нельзя снять эксперта с сохраненной оценкой.",
                        )
                    removals.append(assignment.pk)
    check_assignment_limit(
        program,
        [(a.project_id, a.expert_id) for a in additions],
        [(pid, eid) for (pid, eid), a in existing.items() if a.pk in removals],
    )
    return additions, removals


def write_project_expert_plan(program, additions, removals):
    program.project_expert_assignments.filter(pk__in=removals).delete()
    ProjectExpertAssignment.objects.bulk_create(additions, ignore_conflicts=True)


@transaction.atomic
def save_project_experts(program_id, user, data):
    program = managed_program(program_id, user, lock=True)
    check_revision(program, data["revision"])
    write_project_expert_plan(program, *plan_project_experts(program, data))
    return workspace_data(program)


def pending_expert_invitations(email):
    return ExpertInvitation.objects.filter(
        email__iexact=email, status="pending", expires_at__gt=timezone.now()
    )


def token_invitation(token, *, lock=False, allow_accepted=False):
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        raise Http404
    qs = ExpertInvitation.objects
    if lock:
        qs = qs.select_for_update(of=("self",))
    invitation = get_object_or_404(
        qs.select_related("partner_program"), token_digest=digest(token)
    )
    if (
        invitation.status == "accepted"
        and allow_accepted
        and invitation.expires_at > timezone.now()
    ):
        return invitation
    if invitation.status != "pending" or invitation.expires_at <= timezone.now():
        raise InvitationGone()
    return invitation


@transaction.atomic
def invite(program_id, user, email, *, invitation_id=None, scope=None):
    if invitation_id is not None:
        return resend(program_id, user, invitation_id)
    program = managed_program(program_id, user, lock=True)
    email = email.strip().lower()
    try:
        validate_email(email)
        if len(email) > 254:
            raise DjangoValidationError("Слишком длинный адрес электронной почты.")
    except DjangoValidationError:
        raise ValidationError({"email": "Введите корректный адрес электронной почты."})
    if program.experts.filter(user__email__iexact=email).exists():
        raise WorkspaceConflict("already_expert", "Этот эксперт уже в программе.")
    if scope is None:
        scope = {"all_cases": True, "case_names": []}
    scope = validated_case_scope(program, scope)
    previous = program.expert_invitations.filter(
        email__iexact=email, status="pending"
    ).first()
    if previous and previous.expires_at > timezone.now():
        raise WorkspaceConflict(
            "already_invited", "Приглашение уже отправлено. Можно отправить повторно."
        )
    if previous:
        previous.status = "revoked"
        previous.save(update_fields=["status", "updated_at"])
    invitation = ExpertInvitation(
        partner_program=program, email=email, invited_by=user, **scope
    )
    return _queue_invitation(invitation)


@transaction.atomic
def resend(program_id, user, invitation_id):
    program = managed_program(program_id, user, lock=True)
    invitation = get_object_or_404(program.expert_invitations, pk=invitation_id)
    if invitation.status == "accepted":
        raise WorkspaceConflict("already_accepted", "Приглашение уже принято.")
    if program.experts.filter(user__email__iexact=invitation.email).exists():
        raise WorkspaceConflict("already_expert", "Этот эксперт уже в программе.")
    if (
        program.expert_invitations.filter(
            email__iexact=invitation.email, status="pending"
        )
        .exclude(pk=invitation.pk)
        .exists()
    ):
        raise WorkspaceConflict(
            "already_invited", "Другое приглашение уже отправлено. Обновите список."
        )
    return _queue_invitation(invitation)


def _queue_invitation(invitation):
    token = secrets.token_urlsafe(32)
    invitation.token_digest = digest(token)
    invitation.status = "pending"
    invitation.delivery_status = "queued"
    invitation.expires_at = timezone.now() + timedelta(days=7)
    invitation.save()
    from project_rates.tasks import send_expert_invitation

    def enqueue():
        try:
            send_expert_invitation.delay(invitation.pk, token)
        except Exception:
            ExpertInvitation.objects.filter(
                pk=invitation.pk, token_digest=digest(token), status="pending"
            ).update(delivery_status="failed")

    transaction.on_commit(enqueue)
    return expert_invitation_data(invitation)


@transaction.atomic
def revoke(program_id, user, invitation_id):
    program = managed_program(program_id, user, lock=True)
    invitation = get_object_or_404(
        program.expert_invitations.select_for_update(), pk=invitation_id
    )
    if invitation.status == "accepted":
        raise WorkspaceConflict(
            "already_accepted", "Принятое приглашение нельзя отозвать."
        )
    if invitation.status != "revoked":
        invitation.status = "revoked"
        invitation.save(update_fields=["status", "updated_at"])


def accept_invitation(invitation, user):
    if (
        not user.is_authenticated
        or not user.is_active
        or user.email.lower() != invitation.email.lower()
    ):
        raise PermissionDenied("Войдите в аккаунт с почтой из приглашения.")
    if invitation.status == "accepted":
        if invitation.accepted_by_id != user.pk:
            raise PermissionDenied()
        return
    if invitation.status != "pending" or invitation.expires_at <= timezone.now():
        raise InvitationGone()
    expert, _ = Expert.objects.get_or_create(user=user)
    expert.programs.add(invitation.partner_program)
    ExpertCaseScope.objects.update_or_create(
        partner_program=invitation.partner_program,
        expert=expert,
        defaults={"all_cases": invitation.all_cases, "case_names": invitation.case_names},
    )
    invitation.status = "accepted"
    invitation.accepted_by = user
    invitation.save(update_fields=["status", "accepted_by", "updated_at"])


def _save_joined_scope(program, expert, scope):
    ExpertCaseScope.objects.update_or_create(
        partner_program=program, expert=expert, defaults=scope
    )


def _save_invitation_scope(invitation, scope):
    invitation.all_cases = scope["all_cases"]
    invitation.case_names = scope["case_names"]
    invitation.save(update_fields=["all_cases", "case_names", "updated_at"])


def _check_roster_invitation(invitation):
    if invitation.status == "accepted":
        raise WorkspaceConflict(
            "already_accepted", "Приглашение уже принято. Обновите список экспертов."
        )


@transaction.atomic
def save_case_scope(program_id, user, expert_id, data):
    program = managed_program(program_id, user, lock=True)
    check_revision(program, data["revision"])
    expert = get_object_or_404(program_experts(program.pk), pk=expert_id)
    _save_joined_scope(program, expert, validated_case_scope(program, data))
    return workspace_data(program)


@transaction.atomic
def save_invitation_case_scope(program_id, user, invitation_id, data):
    program = managed_program(program_id, user, lock=True)
    check_revision(program, data["revision"])
    invitation = get_object_or_404(program.expert_invitations, pk=invitation_id)
    _check_roster_invitation(invitation)
    _save_invitation_scope(invitation, validated_case_scope(program, data))
    return workspace_data(program)


def _bulk_roster_selection(program, data):
    check_revision(program, data["revision"])
    expert_ids, invitation_ids = set(data["expert_ids"]), set(data["invitation_ids"])
    action = data["action"]
    if not expert_ids and not invitation_ids:
        raise ValidationError("Выберите экспертов или приглашения.")
    if action not in ("cases", "resend", "revoke"):
        raise ValidationError("Выберите действие с экспертами.")
    if action != "cases" and expert_ids:
        raise ValidationError("Выберите только приглашения.")

    experts = list(program_experts(program.pk).filter(pk__in=expert_ids).order_by("pk"))
    invitations = list(
        program.expert_invitations.filter(pk__in=invitation_ids).order_by("pk")
    )
    if len(experts) != len(expert_ids) or len(invitations) != len(invitation_ids):
        raise ValidationError(
            "Выбор содержит экспертов другой программы или удалённые записи."
        )
    for invitation in invitations:
        _check_roster_invitation(invitation)
    return experts, invitations


@transaction.atomic
def preview_bulk_revoke(program_id, user, data):
    program = managed_program(program_id, user, lock=True)
    _, invitations = _bulk_roster_selection(program, data)
    return [{"id": invitation.pk, "email": invitation.email} for invitation in invitations]


@transaction.atomic
def bulk_experts(program_id, user, data):
    program = managed_program(program_id, user, lock=True)
    experts, invitations = _bulk_roster_selection(program, data)
    action = data["action"]
    if action == "cases":
        scope = validated_case_scope(program, data)
        for expert in experts:
            _save_joined_scope(program, expert, scope)
        for invitation in invitations:
            _save_invitation_scope(invitation, scope)
    else:
        command = resend if action == "resend" else revoke
        for invitation in invitations:
            command(program_id, user, invitation.pk)
    return workspace_data(program)


def my_programs(user):
    from partner_programs.permissions import active_programs
    from project_rates.solution_allocation import assignment_snapshot as solution_assignments

    memberships = active_programs(evaluation_programs(user))
    programs = list(memberships.order_by("name", "pk"))
    assignments = annotated_assignment_queryset().filter(
        expert__user=user, partner_program_id__in=[p.pk for p in programs]
    )
    completed = completed_assignment_ids(assignments)
    counts = {
        row["partner_program_id"]: (row["assigned"], row["completed"])
        for row in assignments.order_by()
        .values("partner_program_id")
        .annotate(assigned=Count("pk"), completed=Count("pk", filter=Q(pk__in=completed)))
    }
    expert_id = Expert.objects.filter(user=user).values_list("pk", flat=True).first()
    rows = []
    for program in programs:
        if program.solution_storage_mode == "solution":
            solution_rows = [
                row for row in solution_assignments(program, include_historical=False)
                if row["expert_id"] == expert_id
            ]
            assigned = len(solution_rows)
            done = sum(row["is_completed"] for row in solution_rows)
        else:
            assigned, done = counts.get(program.pk, (0, 0))
        rows.append(
            {
                **program_card(program),
                "status": "joined",
                "storage_mode": program.solution_storage_mode,
                "can_export_rates": program.solution_storage_mode == "legacy_project"
                and (user.is_staff or user.is_superuser or program.is_manager(user)),
                "assigned": assigned,
                "completed": done,
                "remaining": assigned - done,
            }
        )
    if user.is_active:
        pending = (
            pending_expert_invitations(user.email)
            .filter(partner_program_id__in=active_programs(PartnerProgram.objects.all()).values("pk"))
            .exclude(partner_program_id__in=memberships.values("pk"))
            .select_related("partner_program")
            .order_by("pk")
        )
        rows.extend(
            {
                **program_card(i.partner_program),
                "status": "pending",
                "email": i.email,
                "invitation_id": i.pk,
            }
            for i in pending
        )
    return {"results": rows, "has_access": bool(rows)}
