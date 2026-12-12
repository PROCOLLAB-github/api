"""Organizer-visible team for a project link already resolved in its program."""

from partner_programs.services.evaluation_access import person_name


def project_team_snapshot(link):
    project = link.project

    def member(user, role):
        return {
            "id": user.pk,
            "name": person_name(user),
            "role": role,
            "email": user.email or None,
            "avatar": user.avatar or None,
        }

    members = {project.leader_id: member(project.leader, "Руководитель")}
    for collaborator in project.collaborator_set.select_related("user").order_by("pk"):
        if collaborator.user_id not in members:
            members[collaborator.user_id] = member(
                collaborator.user, collaborator.role or "Участник команды"
            )
    return {
        "project_id": project.pk,
        "program_link_id": link.pk,
        "name": project.name,
        "members": list(members.values()),
    }
