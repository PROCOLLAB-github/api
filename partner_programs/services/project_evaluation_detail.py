"""Single-project read from the organizer results calculation."""

from django.shortcuts import get_object_or_404

from partner_programs.services.results import results_data


def project_evaluation_detail(program, link_id):
    link = get_object_or_404(program.program_projects.select_related("project"), pk=link_id)
    snapshot = results_data(
        program,
        {"search": "", "case_scope": "all", "order": "desc", "scope": "all"},
        project_link_id=link.pk,
    )
    result = next(
        (project for group in snapshot["groups"] for project in group["projects"]), None
    )
    return {
        "program_id": program.pk,
        "program_link_id": link.pk,
        "project_id": link.project_id,
        "name": link.project.name,
        "submitted": link.submitted,
        "criteria": snapshot["criteria"],
        "result": result,
    }
