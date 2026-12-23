"""Rehearse an API code rollback with CI credentials for a loopback PostgreSQL server."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4
from zipfile import ZipFile

BASELINE = "19029b3b4dbea8348ec44f7456539b593f657d29"
ANSWER = "Сохранённый ответ"
UPLOAD_BODY = b"%PDF-1.4\nrollback rehearsal\n"


def report(message):
    sys.stdout.write(message + "\n")
    sys.stdout.flush()


def require_status(response, expected):
    assert response.status_code == expected, (
        response.status_code,
        expected,
        getattr(response, "data", None),
    )
    return getattr(response, "data", None)


def export_url(program_id):
    return f"/programs/{program_id}/management/participants/export-jobs/"


def verify_export(client, program_id, job_id):
    url = f"{export_url(program_id)}{job_id}/"
    data = require_status(client.get(url), 200)
    assert data["status"] == "ready", data
    response = client.get(url + "download/")
    require_status(response, 200)
    assert response.content.startswith(b"PK")


def write_records(client, program_id, phase):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from unittest.mock import patch

    from files.models import UserFile

    link = "https://rehearsal.invalid/{}.pdf".format(phase)
    with patch("files.service.SelectelSwiftStorage._upload", return_value=link) as upload:
        response = client.post(
            "/files/",
            {"file": SimpleUploadedFile(f"{phase}.pdf", UPLOAD_BODY, "application/pdf")},
            format="multipart",
        )
    assert require_status(response, 201)["url"] == link
    upload.assert_called_once()
    assert UserFile.objects.get(link=link).size == len(UPLOAD_BODY)

    draft = require_status(
        client.post(
            "/programs/drafts/",
            {
                "name": phase,
                "format": "case_championship",
                "idempotency_key": str(uuid4()),
            },
            format="json",
        ),
        201,
    )
    draft_id = draft["id"]
    label = f"Поле {phase}"
    fields = require_status(
        client.post(
            f"/programs/{draft_id}/management/settings/project-fields/",
            {"label": label, "field_type": "text", "options": []},
            format="json",
        ),
        201,
    )["fields"]
    field_id = next(field["id"] for field in fields if field["label"] == label)

    job_id = require_status(
        client.post(export_url(program_id), {"query": {"search": ""}}, format="json"),
        202,
    )["id"]
    verify_export(client, program_id, job_id)
    return {"link": link, "draft": draft_id, "field": field_id, "job": job_id}


def submit_legacy_project(link, field_id):
    from rest_framework.test import APIClient

    api = APIClient()
    api.force_authenticate(link.project.leader)
    url = f"/programs/partner-program-projects/{link.pk}/"
    require_status(
        api.put(
            url + "fields/", [{"field_id": field_id, "value_text": ANSWER}], format="json"
        ),
        200,
    )
    require_status(api.post(url + "submit/"), 200)
    return link


def edit_candidate_form(client, program_id, field_id):
    url = f"/programs/{program_id}/management/project-form/"
    form = require_status(client.get(url), 200)
    field = next(field for field in form["fields"] if field["id"] == field_id)
    body = {
        "expected_updated_at": form["updated_at"].isoformat(),
        "expected_revision": form["revision"],
        "cases": [case["name"] for case in form["cases"]],
        "fields": [
            {
                **{
                    key: field[key]
                    for key in ("id", "field_type", "is_required", "help_text", "options")
                },
                "label": "Изменено в новой версии",
                "is_visible": False,
            }
        ],
        "sections": {"partners": False},
    }
    updated = require_status(client.put(url, body, format="json"), 200)
    assert updated["sections"]["partners"] is False
    assert updated["fields"][0]["is_visible"] is False


def run_phase(phase, evidence_path):
    # This script lives in the candidate checkout, but Django imports must come from the selected code.
    checkout = Path.cwd()
    sys.path.insert(0, str(checkout))

    import django
    from django.test import override_settings

    django.setup()
    with override_settings(
        ALLOWED_HOSTS=["testserver"],
        CELERY_BROKER_URL="memory://",
        CELERY_RESULT_BACKEND="cache+memory://",
    ):
        exercise_api(phase, evidence_path, checkout)


def exercise_api(phase, evidence_path, checkout):
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Permission
    from django.db import connection
    from rest_framework.test import APIClient

    from files.models import UserFile
    from partner_programs.models import (
        PartnerProgram,
        PartnerProgramField,
        PartnerProgramFieldValue,
        PartnerProgramProject,
        ParticipantExportJob,
    )
    from partner_programs.tests.helpers import (
        create_partner_program,
        create_program_field,
        create_program_member,
        create_program_project,
        create_project,
        create_user,
    )
    from procollab import settings_ci

    assert Path(settings_ci.__file__).resolve().is_relative_to(checkout.resolve())
    assert connection.vendor == "postgresql"
    modern = phase in {"candidate", "verify"}
    if modern:
        assert not getattr(settings, "PROGRAM_SOLUTIONS_ENABLED", False)

    if phase == "before":
        manager = create_user(
            email="rehearsal@example.invalid", password=None, is_active=True
        )
        manager.user_permissions.add(
            Permission.objects.get(codename="add_partnerprogram")
        )
        program = create_partner_program(is_competitive=True)
        program.managers.add(manager)
        participant = create_program_member(program, data={"answer": ANSWER})
        field = create_program_field(
            program, field_type="select", options=[ANSWER, "Другой ответ"]
        )
        submission = submit_legacy_project(create_program_project(program), field.pk)
        answer = PartnerProgramFieldValue.objects.get(
            field=field, program_project=submission
        )
        evidence = {
            "program": program.pk,
            "manager": manager.pk,
            "participant": participant.pk,
            "field": field.pk,
            "submission": submission.pk,
            "answer": answer.pk,
            "writes": {},
            "late_submissions": [],
        }
    else:
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        manager = get_user_model().objects.get(pk=evidence["manager"])
        program = PartnerProgram.objects.get(pk=evidence["program"])

    client = APIClient()
    client.force_authenticate(manager)
    for writer, row in evidence["writes"].items():
        file = UserFile.objects.get(link=row["link"], user=manager)
        draft = PartnerProgram.objects.get(pk=row["draft"], draft=True, name=writer)
        field = PartnerProgramField.objects.get(pk=row["field"], partner_program=draft)
        verify_export(client, program.pk, row["job"])
        if modern:
            assert file.detected_mime_type == (
                "application/pdf" if writer == "candidate" else ""
            )
            assert draft.solution_storage_mode == "legacy_project"
            assert field.is_visible
            assert ParticipantExportJob.objects.get(pk=row["job"]).filters == {}

    assert program.partner_program_profiles.get(
        pk=evidence["participant"]
    ).partner_program_data == {"answer": ANSWER}
    answer = PartnerProgramFieldValue.objects.get(pk=evidence["answer"])
    assert answer.value_text == ANSWER and answer.field_id == evidence["field"]
    submission = PartnerProgramProject.objects.get(pk=evidence["submission"])
    assert submission.submitted
    if modern:
        fields = submission.submitted_form["fields"]
        assert [row["options"] for row in fields if row["id"] == evidence["field"]] == [
            [ANSWER, "Другой ответ"]
        ]
        require_status(client.get(f"/programs/{program.pk}/published-solutions/"), 404)
        for link_id in evidence["late_submissions"]:
            body = require_status(
                client.get(f"/programs/partner-program-projects/{link_id}/fields/"), 200
            )
            assert body["submitted"]
            assert [(field["id"], field["value"]) for field in body["fields"]] == [
                (evidence["field"], ANSWER)
            ]

    if phase != "verify":
        evidence["writes"][phase] = write_records(client, program.pk, phase)
    if phase in {"old-on-new-schema", "rollback"}:
        leader = create_user(
            email=f"{phase}@example.invalid", password=None, is_active=True
        )
        project = create_project(leader=leader)
        late = submit_legacy_project(
            create_program_project(program, project=project), evidence["field"]
        )
        evidence["late_submissions"].append(late.pk)
    if phase == "candidate":
        edit_candidate_form(client, program.pk, evidence["field"])
        evidence["snapshot"] = submission.submitted_form
    if phase == "rollback":
        url = f"/programs/{program.pk}/management/settings/project-fields/{evidence['field']}/"
        require_status(
            client.patch(url, {"label": "Изменено после возврата"}, format="json"), 200
        )
    if phase == "verify":
        field = PartnerProgramField.objects.get(pk=evidence["field"])
        assert field.label == "Изменено после возврата" and not field.is_visible
        assert program.project_sections["partners"] is False
        assert submission.submitted_form == evidence["snapshot"]

    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    report(f"PASS {phase}")


def rehearse(candidate, baseline, evidence_path, env):
    command = [sys.executable, "-B"]
    worker = [*command, str(Path(__file__).resolve())]
    migrate = [*command, "manage.py", "migrate", "--noinput", "--verbosity", "0"]
    subprocess.run(migrate, cwd=baseline, env=env, check=True)

    for phase, checkout in (
        ("before", baseline),
        ("old-during-migration", baseline),
        ("old-on-new-schema", baseline),
        ("candidate", candidate),
        ("rollback", baseline),
        ("verify", candidate),
    ):
        if phase == "old-during-migration":
            # Check writes before the repair migration can conceal missing defaults.
            subprocess.run(
                [*migrate, "files", "0008"], cwd=candidate, env=env, check=True
            )
            subprocess.run(
                [*migrate, "partner_programs", "0048"], cwd=candidate, env=env, check=True
            )
        if phase == "old-on-new-schema":
            subprocess.run(migrate, cwd=candidate, env=env, check=True)
        subprocess.run(
            [*worker, phase, str(evidence_path)], cwd=checkout, env=env, check=True
        )


def main():
    import psycopg2
    from psycopg2 import sql

    candidate = Path.cwd()
    host = os.environ.get("DATABASE_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "::1"}:
        raise SystemExit("Use an isolated PostgreSQL server on loopback.")

    database = f"rollback_rehearsal_{uuid4().hex}"
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "procollab.settings_ci",
        "DATABASE_NAME": database,
        "DATABASE_HOST": host,
        "PROGRAM_SOLUTIONS_ENABLED": "False",
        "NEXTGEN_SURFACE_ENABLED": "False",
        "AUTOPOSTING_ON": "False",
        "LOGURU_FILE_LOGGING": "False",
    }
    with tempfile.TemporaryDirectory(prefix="procollab-rollback-") as directory:
        temp = Path(directory)
        archive = temp / "baseline.zip"
        baseline = temp / "baseline"
        subprocess.run(
            [
                "git",
                "-c",
                "core.autocrlf=false",
                "archive",
                "--output",
                str(archive),
                BASELINE,
            ],
            check=True,
        )
        with ZipFile(archive) as source:
            source.extractall(baseline)
        conn = psycopg2.connect(
            dbname=os.environ["DATABASE_NAME"],
            user=os.environ["DATABASE_USER"],
            password=os.environ.get("DATABASE_PASSWORD", ""),
            port=os.environ.get("DATABASE_PORT", "5432"),
            host=host,
        )
        conn.autocommit = True
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database))
                )
                try:
                    report(
                        f"Testing API baseline {BASELINE} against the candidate schema"
                    )
                    rehearse(candidate, baseline, temp / "evidence.json", env)
                finally:
                    cursor.execute(
                        sql.SQL("DROP DATABASE {}").format(sql.Identifier(database))
                    )
        finally:
            conn.close()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        run_phase(sys.argv[1], Path(sys.argv[2]))
