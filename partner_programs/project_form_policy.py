"""Visibility rules for the project answers owned by a program link."""

from partner_programs.constants import PROGRAM_CASE_FIELD_NAME


PROJECT_SECTIONS = ("partners", "achievements", "vacancies", "program_data")
STANDARD_FIELDS = frozenset({"project_description", "project_presentation"})


def project_sections(program):
    return {key: program.project_sections.get(key, True) for key in PROJECT_SECTIONS}


def visible_project_fields(program):
    fields = program.fields.filter(is_visible=True).order_by("pk")
    if not project_sections(program)["program_data"]:
        fields = fields.filter(name__in=(PROGRAM_CASE_FIELD_NAME, "project_description"))
    return fields
