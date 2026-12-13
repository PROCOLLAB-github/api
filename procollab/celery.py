import os

from celery import Celery

from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "procollab.settings")


app = Celery("procollab")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

app.conf.task_serializer = "json"
app.conf.beat_schedule = {
    "outdate_vacancy": {
        "task": "vacancy.tasks.email_notificate_vacancy_outdated",
        # "schedule": crontab(minute=0, hour=0),
        "schedule": crontab(minute="*"),
    },
    "program_scenarios_mailings": {
        "task": "mailing.tasks.run_program_mailings",
        "schedule": crontab(minute=0, hour=10),
    },
    "publish_finished_program_projects": {
        "task": "partner_programs.tasks.publish_finished_program_projects_task",
        "schedule": crontab(minute=0, hour=6),
    },
    "publish_finished_program_solutions": {
        "task": "partner_programs.tasks.publish_finished_program_solutions_task",
        "schedule": crontab(minute=0, hour=6),
    },
}

app.conf.beat_schedule["retry_attention_reminders"] = {
    "task": "partner_programs.tasks.dispatch_attention_reminders",
    "schedule": crontab(minute="*/5"),
}

app.conf.beat_schedule["participant_exports"] = {
    "task": "partner_programs.tasks.recover_participant_exports",
    "schedule": crontab(minute="*"),
}

app.conf.beat_schedule["program_certificates"] = {
    "task": "partner_programs.tasks.dispatch_program_certificates",
    "schedule": crontab(minute="*"),
}

app.conf.beat_schedule["registration_connection_emails"] = {
    "task": "partner_programs.tasks.dispatch_registration_connection_emails",
    "schedule": crontab(minute="*"),
}

if __name__ == "__main__":
    app.start()
