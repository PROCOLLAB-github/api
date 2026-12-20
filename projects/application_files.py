from django.db.models import Q

from partner_programs.models import PartnerProgramFieldValue, PartnerProgramProject


APPLICATION_FILE_IN_USE = "Файл используется в проекте конкурсной программы."


def used_by_competitive_project(url):
    """Keep uploaded media reachable while a competitive project relies on it."""
    project_assets = (
        Q(project__presentation_address=url)
        | Q(project__image_address=url)
        | Q(project__cover_image_address=url)
        | Q(project__cover_id=url)
    )
    if PartnerProgramProject.objects.filter(
        project_assets, partner_program__is_competitive=True
    ).exists():
        return True
    return PartnerProgramFieldValue.objects.filter(
        program_project__submitted=True,
        program_project__partner_program__is_competitive=True,
        field__field_type="file",
        value_text=url,
    ).exists()
