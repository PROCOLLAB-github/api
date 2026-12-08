"""Admin integration uses ordinary ModelForm validation, not a separate Case admin."""

from django.core.exceptions import ValidationError
from django.forms import ModelForm
from django.forms.models import BaseInlineFormSet

from partner_programs.services.case_fields import case_field_has_values
from partner_programs.models import PartnerProgramField
from partner_programs.project_form import (
    PROJECT_FIELD_REQUIRED_DEFAULT,
    protected_project_field,
)
from partner_programs.services.field_values import (
    FIELD_VALUES_FROZEN_MESSAGE,
    program_field_values_are_frozen,
)


class ProgramFieldForm(ModelForm):
    class Meta:
        model = PartnerProgramField
        fields = "__all__"
        labels = {"is_required": "Обязательное поле"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance._state.adding and "is_required" in self.fields:
            self.initial.setdefault("is_required", PROJECT_FIELD_REQUIRED_DEFAULT)


class ProgramFieldInlineFormSet(BaseInlineFormSet):
    """Do not cascade-delete used case values through a definition inline."""

    def clean(self):
        super().clean()
        for form in self.deleted_forms:
            from partner_programs.solution_forms import answer_count

            field = form.instance
            if not field.pk:
                continue
            if case_field_has_values(field) or (
                field.partner_program.solution_storage_mode == "solution"
                and answer_count(field)
            ):
                raise ValidationError(
                    "Нельзя удалить системное поле с выбранными кейсами."
                )
            if protected_project_field(field):
                raise ValidationError(
                    "Стандартное поле или поле с ответами можно скрыть."
                )


class ProgramFieldValueInlineFormSet(BaseInlineFormSet):
    """Admin skips model errors on DELETE forms, so enforce frozen deletion here."""

    def clean(self):
        super().clean()
        if any(form.instance.pk for form in self.deleted_forms):
            if program_field_values_are_frozen(self.instance):
                raise ValidationError(FIELD_VALUES_FROZEN_MESSAGE)
