from django import forms
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from partner_programs.certificate_models import ProgramCertificateAsset
from partner_programs.services import certificates


ELEMENT_LABELS = {
    "title": "Заголовок",
    "subtitle": "Подзаголовок",
    "name": "Имя участника",
    "program": "Название программы",
    "date": "Дата выдачи",
    "number": "Номер сертификата",
    "director": "Имя директора",
    "position": "Должность",
    "signature": "Подпись",
}
FONT_CHOICES = (
    ("mont", "Mont"),
    ("mont-regular", "Mont Regular"),
    ("mont-light", "Mont Light"),
    ("mont-bold", "Mont Bold"),
    ("pt-serif", "PT Serif"),
    ("lobster", "Lobster"),
)
ASSET_LABELS = {
    "background": "Фон",
    "signature": "Изображение подписи",
    "font": "Шрифт",
}


class CertificateAssetForm(forms.Form):
    kind = forms.ChoiceField(label="Тип файла", choices=ASSET_LABELS.items())
    file = forms.FileField(
        label="Файл",
        help_text="Фон — PNG или JPG, подпись — PNG до 10 МБ. Шрифт — TTF или OTF до 2 МБ.",
    )


class CertificateSettingsForm(forms.Form):
    revision = forms.IntegerField(
        label="Версия шаблона",
        min_value=1,
        widget=forms.HiddenInput,
        error_messages={
            code: "Обновите страницу и повторите сохранение."
            for code in ("invalid", "required", "min_value")
        },
    )
    orientation = forms.ChoiceField(
        label="Ориентация А4",
        choices=(("landscape", "Альбомная"), ("portrait", "Книжная")),
    )
    background_id = forms.TypedChoiceField(
        label="Фон", coerce=int, empty_value=None, required=False
    )
    signature_id = forms.TypedChoiceField(
        label="Изображение подписи", coerce=int, empty_value=None, required=False
    )
    title = forms.CharField(
        label="Текст заголовка", required=False, max_length=certificates.TITLE_MAX_LENGTH
    )
    director = forms.CharField(label="Имя директора", required=False, max_length=250)
    position = forms.CharField(label="Должность", required=False, max_length=250)
    audience = forms.ChoiceField(
        label="Получатели",
        choices=(
            ("submitted", "Участники, подавшие проект"),
            ("all", "Все зарегистрированные участники"),
        ),
    )
    timing = forms.ChoiceField(
        label="Время запуска",
        choices=(("manual", "Сразу после запуска"), ("scheduled", "По расписанию")),
    )
    scheduled_at = forms.DateTimeField(
        label="Дата и время запуска",
        required=False,
        help_text="По московскому времени.",
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "step": "1"}, format="%Y-%m-%dT%H:%M:%S"
        ),
    )
    send_email = forms.BooleanField(label="Отправлять письма", required=False)
    subject = forms.CharField(label="Тема письма", max_length=200)
    message = forms.CharField(
        label="Текст письма",
        max_length=5000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Подстановки: {name}, {program}, {date}, {number}.",
    )

    def __init__(self, *args, program, draft, revision, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.update(
            {key: draft[key] for key in self.fields if key in draft},
            revision=revision,
            scheduled_at=parse_datetime(draft["scheduled_at"])
            if draft["scheduled_at"]
            else None,
        )
        assets = {}
        for asset_id, kind, name in (
            ProgramCertificateAsset.objects.filter(program=program)
            .order_by("pk")
            .values_list("pk", "kind", "name")
        ):
            assets.setdefault(kind, []).append((asset_id, name))

        for kind in ("background", "signature"):
            self.fields[f"{kind}_id"].choices = [("", "Без файла"), *assets.get(kind, ())]
        font_choices = [
            *FONT_CHOICES,
            *((f"custom-{asset_id}", name) for asset_id, name in assets.get("font", ())),
        ]
        self.settings_fields = [self[name] for name in self.fields if name != "revision"]
        self.elements = []
        for element in certificates.ELEMENTS:
            box = draft["layout"][element]
            fields = {}
            if element != "name":
                fields["visible"] = forms.BooleanField(
                    label="Показывать на сертификате",
                    required=False,
                    initial=element not in draft["hidden_elements"],
                )
            for key, label, min_value, max_value in (
                ("x", "Слева, %", 0, 100),
                ("y", "Сверху, %", 0, 100),
                ("width", "Ширина, %", 2, 100),
                ("height", "Высота, %", 1, 100),
            ):
                fields[key] = forms.FloatField(
                    label=label,
                    min_value=min_value,
                    max_value=max_value,
                    initial=box[key],
                )
            fields["rotation"] = forms.IntegerField(
                label="Поворот, °",
                min_value=certificates.MIN_ROTATION,
                max_value=certificates.MAX_ROTATION,
                initial=box["rotation"],
                error_messages={
                    "invalid": "Укажите угол поворота целым числом.",
                    "min_value": "Угол поворота должен быть от −180 до 180 градусов.",
                    "max_value": "Угол поворота должен быть от −180 до 180 градусов.",
                },
            )
            if element != "signature":
                fields.update(
                    font_family=forms.ChoiceField(
                        label="Шрифт", choices=font_choices, initial=box["font_family"]
                    ),
                    font_size=forms.FloatField(
                        label="Размер шрифта, пт",
                        min_value=8,
                        max_value=72,
                        initial=box["font_size"],
                    ),
                )
            for key, field in fields.items():
                self.fields[f"{key}_{element}"] = field
            self.elements.append(
                (ELEMENT_LABELS[element], [self[f"{key}_{element}"] for key in fields])
            )

    @property
    def layout_fields(self):
        for label, fields in self.elements:
            yield label, fields, any(field.errors for field in fields)

    def updated_draft(self, previous):
        data = self.cleaned_data
        draft = certificates.normalized_draft(previous)
        for key in (
            "orientation",
            "background_id",
            "signature_id",
            "title",
            "director",
            "position",
            "audience",
            "timing",
            "send_email",
            "subject",
            "message",
        ):
            draft[key] = data[key]
        scheduled_at = data["scheduled_at"]
        if not scheduled_at:
            draft["scheduled_at"] = None
        elif not self.initial["scheduled_at"] or scheduled_at != self.initial[
            "scheduled_at"
        ].replace(microsecond=0):
            draft["scheduled_at"] = timezone.localtime(scheduled_at).isoformat()
        draft["show_text"] = True
        draft["hidden_elements"] = [
            key
            for key in certificates.ELEMENTS
            if key != "name" and not data[f"visible_{key}"]
        ]
        for element, box in draft["layout"].items():
            for key in box:
                field = f"{key}_{element}"
                if field in data:
                    box[key] = data[field]
        return draft
