from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    Http404,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotFound,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import translation
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from rest_framework.exceptions import APIException, ValidationError

from partner_programs.admin_certificate_forms import (
    CertificateAssetForm,
    CertificateSettingsForm,
)
from partner_programs.services import certificate_operations as operations
from partner_programs.services import certificates
from partner_programs.services.certificate_journal import (
    ATTENTION_FILTERS,
    JOURNAL_FILTERS,
    CertificateJournal,
    published_archive,
    queue_selection,
)
from partner_programs.services.evaluation_access import (
    is_evaluation_manager,
    managed_program,
)


ROUTE = "partner_programs_partnerprogram_certificate_"
PDF_LABELS = {"pending": "Готовится", "ready": "Готов", "failed": "Ошибка PDF"}
EMAIL_LABELS = {
    "not_planned": "Не запланировано",
    "pending": "Ожидает отправки",
    "sending": "Отправляется",
    "sent": "Отправлено",
    "failed": "Ошибка отправки",
}
QUEUE_ACTIONS = {
    "activate": "Выдача запущена.",
    "pause": "Выдача приостановлена.",
    "resume": "Выдача возобновлена.",
}
SELECTION_ACTIONS = {
    "send": "Отправить письма",
    "refresh": "Обновить PDF без писем",
    "retry": "Повторить обработку ошибок",
    "archive": "Скачать ZIP с обновлёнными PDF",
    "published_archive": "Скачать ZIP с сохранёнными PDF",
}


def _error_text(detail):
    if isinstance(detail, dict):
        detail = detail.values()
    elif not isinstance(detail, (tuple, list)):
        return str(detail)
    return " ".join(_error_text(item) for item in detail)


def _translated(view):
    @wraps(view)
    def inner(request, *args, **kwargs):
        with translation.override("ru"):
            try:
                return view(request, *args, **kwargs)
            except PermissionDenied as error:
                return HttpResponseForbidden(
                    str(error), content_type="text/plain; charset=utf-8"
                )
            except Http404:
                return HttpResponseNotFound(
                    "Запрошенные данные сертификатов не найдены.",
                    content_type="text/plain; charset=utf-8",
                )

    return inner


class ProgramCertificatesAdminMixin:
    def get_urls(self):
        return [
            path(
                "<int:object_id>/" + route,
                self.admin_site.admin_view(_translated(view)),
                name=ROUTE + name,
            )
            for route, name, view in (
                ("certificate-settings/", "settings", self.certificate_settings),
                ("certificate-settings/action/", "action", self.certificate_action),
                (
                    "certificate-settings/assets/<int:asset_id>/",
                    "asset",
                    self.certificate_asset,
                ),
                ("certificate-journal/", "journal", self.certificate_journal),
                ("certificate-journal/zip/", "journal_zip", self.certificate_journal_zip),
                (
                    "certificate-journal/retry/",
                    "journal_retry",
                    self.certificate_journal_retry,
                ),
                (
                    "certificate-journal/selection/",
                    "journal_selection",
                    self.certificate_selection,
                ),
                (
                    "certificate-journal/pdf/<uuid:certificate_id>/",
                    "pdf",
                    self.certificate_pdf,
                ),
            )
        ] + super().get_urls()

    def can_manage_certificates(self, request, program):
        return self.has_change_permission(request, program) and is_evaluation_manager(
            request.user, program
        )

    def _managed_certificate_program(self, request, object_id, *, lock=False):
        program = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self.can_manage_certificates(request, program):
            raise PermissionDenied(
                "У вас нет доступа к управлению сертификатами программы."
            )
        if lock:
            try:
                return managed_program(object_id, request.user, lock=True)
            except APIException as error:
                raise PermissionDenied(
                    "У вас нет доступа к управлению сертификатами программы."
                ) from error
        return program

    def _certificate_context(self, request, program, title):
        request.current_app = self.admin_site.name
        return {
            **self.admin_site.each_context(request),
            "title": title,
            "program": program,
            "change_url": reverse(
                "admin:partner_programs_partnerprogram_change", args=[program.pk]
            ),
        }

    def _settings_page(self, request, program, *, form=None, asset_form=None):
        state = certificates.state(program)
        context = self._certificate_context(request, program, "Сертификаты")
        context.update(
            state=state,
            form=form
            if form is not None
            else CertificateSettingsForm(
                program=program, draft=state["draft"], revision=state["revision"]
            ),
            asset_form=asset_form if asset_form is not None else CertificateAssetForm(),
        )
        return render(
            request, "partner_programs/admin/certificate_settings.html", context
        )

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def certificate_settings(self, request, object_id):
        program = self._managed_certificate_program(request, object_id)
        if request.method != "POST":
            return self._settings_page(request, program)

        state = certificates.state(program)
        form = CertificateSettingsForm(
            request.POST,
            program=program,
            draft=state["draft"],
            revision=state["revision"],
        )
        if form.is_valid():
            try:
                with transaction.atomic():
                    program = self._managed_certificate_program(
                        request, object_id, lock=True
                    )
                    config = certificates.draft_for_update(program, form.cleaned_data)
                    certificates.save_draft(
                        program, config, form.updated_draft(config.draft)
                    )
            except APIException as error:
                form.add_error(None, _error_text(error.detail))
            else:
                self.message_user(
                    request, "Настройки сертификата сохранены.", messages.SUCCESS
                )
                return redirect("admin:" + ROUTE + "settings", object_id)
        return self._settings_page(request, program, form=form)

    @method_decorator(require_POST)
    def certificate_action(self, request, object_id):
        program = self._managed_certificate_program(request, object_id)
        action = request.POST.get("action")
        try:
            if action == "upload":
                form = CertificateAssetForm(request.POST, request.FILES)
                if form.is_valid():
                    data = form.cleaned_data
                    try:
                        certificates.upload_asset(program, data["kind"], data["file"])
                    except APIException as error:
                        form.add_error(None, _error_text(error.detail))
                    else:
                        self.message_user(
                            request,
                            "Файл загружен. Выберите его в шаблоне.",
                            messages.SUCCESS,
                        )
                        return redirect("admin:" + ROUTE + "settings", object_id)
                return self._settings_page(request, program, asset_form=form)

            if action == "preview":
                content = operations.preview_pdf(program, request.POST)
                return operations.pdf_response(content, "certificate-preview")

            if action == "test":
                operations.request_test_email(program, request.user, request.POST)
                notice = operations.TEST_EMAIL_QUEUED
            elif action in QUEUE_ACTIONS:
                if action == "activate" and request.POST.get("confirm") != "yes":
                    raise ValidationError("Подтвердите запуск выдачи.")
                with transaction.atomic():
                    program = self._managed_certificate_program(
                        request, object_id, lock=True
                    )
                    if action == "activate":
                        operations.activate(
                            program,
                            request.POST,
                            request.build_absolute_uri("/").rstrip("/"),
                        )
                    else:
                        operations.set_queue_state(program, action)
                notice = QUEUE_ACTIONS[action]
            else:
                raise ValidationError("Выберите действие с сертификатами.")
        except APIException as error:
            self.message_user(request, _error_text(error.detail), messages.ERROR)
        else:
            self.message_user(request, notice, messages.SUCCESS)
        return redirect("admin:" + ROUTE + "settings", object_id)

    @method_decorator(require_safe)
    def certificate_asset(self, request, object_id, asset_id):
        program = self._managed_certificate_program(request, object_id)
        return operations.asset_response(program, asset_id)

    @method_decorator(require_safe)
    def certificate_journal(self, request, object_id):
        program = self._managed_certificate_program(request, object_id)
        context = self._certificate_context(request, program, "Журнал сертификатов")
        context.update(
            status_filters=JOURNAL_FILTERS.items(),
            selection_actions=SELECTION_ACTIONS.items(),
        )
        template = "partner_programs/admin/certificate_journal.html"
        try:
            journal = CertificateJournal(program, request.GET)
        except ValidationError:
            context["error"] = "Проверьте фильтр, строку поиска и номер страницы."
            return render(request, template, context, status=400)

        page = journal.data()
        for row in page["results"]:
            row["pdf_label"] = PDF_LABELS[row["pdf_status"]]
            row["email_label"] = EMAIL_LABELS[row["email_status"]]
        query = journal.query
        offset, limit = query["offset"], query["limit"]
        if offset:
            context["previous_query"] = urlencode(
                {**query, "offset": max(0, offset - limit)}
            )
        if offset + limit < page["count"]:
            context["next_query"] = urlencode({**query, "offset": offset + limit})
        context.update(
            page=page,
            query=query,
            archive_query=urlencode(
                {"status": query["status"], "search": query["search"]}
            ),
            allow_retry=page["count"] and query["status"] in ATTENTION_FILTERS,
            revision=journal.config.revision if journal.config else 1,
        )
        return render(request, template, context)

    @method_decorator(require_safe)
    def certificate_journal_zip(self, request, object_id):
        program = self._managed_certificate_program(request, object_id)
        try:
            journal = CertificateJournal(program, request.GET)
        except ValidationError:
            return HttpResponseBadRequest("Проверьте фильтр и строку поиска.")
        return published_archive(journal.rows)

    def _journal_action(self, request, object_id, *, retry_filter=False):
        program = self._managed_certificate_program(request, object_id)
        journal_url = reverse("admin:" + ROUTE + "journal", args=[program.pk])
        try:
            query = CertificateJournal(program, request.POST).query
            journal_url += "?" + urlencode(query)
            action = "retry" if retry_filter else request.POST.get("action")
            if action not in SELECTION_ACTIONS:
                raise ValidationError("Выберите действие с сертификатами.")
            if retry_filter and query["status"] not in ATTENTION_FILTERS:
                raise ValidationError("Выберите фильтр ошибок.")
            if action != "published_archive" and request.POST.get("confirm") != "yes":
                raise ValidationError(
                    "Подтвердите повтор обработки."
                    if action == "retry"
                    else "Подтвердите действие с выбранными сертификатами."
                )
            data = {**query, "revision": request.POST.get("revision"), "action": action}
            ids = request.POST.getlist("ids")
            if retry_filter or request.POST.get("scope") == "all":
                data.update(all_matching=True, excluded_ids=[] if retry_filter else ids)
            else:
                data["ids"] = ids
            base_url = request.build_absolute_uri("/").rstrip("/")
            with transaction.atomic():
                program = self._managed_certificate_program(request, object_id, lock=True)
                if action in ("archive", "published_archive"):
                    data["published_only"] = action == "published_archive"
                    return operations.selected_archive(program, data, base_url)
                result = queue_selection(program, data, base_url)
        except APIException as error:
            self.message_user(request, _error_text(error.detail), messages.ERROR)
        else:
            if result["count"]:
                message = (
                    f"Поставлено в очередь на повтор: {result['count']}."
                    if action == "retry"
                    else f"Поставлено в очередь: {result['count']}."
                )
                if result["skipped"]:
                    message += f" Пропущено: {result['skipped']}."
                self.message_user(request, message, messages.SUCCESS)
            else:
                self.message_user(
                    request, "Нет сертификатов для обработки.", messages.INFO
                )
        return redirect(journal_url)

    @method_decorator(require_POST)
    def certificate_journal_retry(self, request, object_id):
        return self._journal_action(request, object_id, retry_filter=True)

    @method_decorator(require_POST)
    def certificate_selection(self, request, object_id):
        return self._journal_action(request, object_id)

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def certificate_pdf(self, request, object_id, certificate_id):
        program = self._managed_certificate_program(request, object_id)
        if request.method != "POST":
            return operations.published_pdf(program, certificate_id)
        journal_url = reverse("admin:" + ROUTE + "journal", args=[program.pk])
        try:
            query = CertificateJournal(program, request.POST).query
            journal_url += "?" + urlencode(query)
            with transaction.atomic():
                program = self._managed_certificate_program(request, object_id, lock=True)
                return operations.updated_pdf(
                    program,
                    certificate_id,
                    request.POST,
                    request.build_absolute_uri("/").rstrip("/"),
                )
        except APIException as error:
            self.message_user(request, _error_text(error.detail), messages.ERROR)
        return redirect(journal_url)
