from collections import Counter, defaultdict
from datetime import datetime
from statistics import median

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from report_assistant.calculations import MSK, TITLES
from report_assistant.models import ReportAttempt, ReportResult


class Command(BaseCommand):
    help = "Сводка использования помощника за календарный месяц по Москве. Без текста и данных участников."

    def add_arguments(self, parser):
        parser.add_argument("--month", help="Месяц в формате ГГГГ-ММ")
        parser.add_argument("--purge-expired", action="store_true", help="Удалить истекшие результаты.")

    def handle(self, *args, **options):
        month = options.get("month") or timezone.now().astimezone(MSK).strftime("%Y-%m")
        try:
            start = datetime.strptime(month, "%Y-%m").replace(tzinfo=MSK)
            end = start.replace(year=start.year + start.month // 12, month=1 + start.month % 12)
        except ValueError:
            raise CommandError("Укажите месяц в формате ГГГГ-ММ.") from None
        if options.get("purge_expired"):
            ReportResult.objects.filter(expires_at__lte=timezone.now()).delete()
        rows = ReportAttempt.objects.filter(created_at__gte=start, created_at__lt=end).order_by("created_at")
        counts = defaultdict(Counter)
        times = defaultdict(lambda: defaultdict(list))
        for row in rows.iterator(chunk_size=1000):
            metric = row.metric or "other"
            counter = counts[metric]
            counter[row.kind] += 1
            counter["retry"] += int(row.retry)
            counter["cost"] += row.cost_microrub
            counter["unknown"] += int(row.cost_uncertain)
            counter["input"] += row.input_tokens
            counter["output"] += row.output_tokens
            if row.kind in ("shown", "download"):
                times[metric][row.kind].append(row.scenario_ms)
        self.stdout.write(f"Месяц {month} по Москве. Суммы в рублях, включая резерв при неизвестном расходе.")
        for metric, title in {**TITLES, "other": "Без определенного показателя"}.items():
            data = counts[metric]
            cost = data["cost"] / 10**6
            average = f"{cost / data['report']:.6f}" if data["report"] else "нет отчетов"
            requests = sum(
                data[key] for key in ("started", "report", "clarify", "unsupported", "error", "limit")
            )
            self.stdout.write(
                f"{title}. Запросов {requests}, готово {data['report']}, показано {data['shown']}, "
                f"уточнений {data['clarify']}, отказов {data['unsupported']}, ошибок {data['error']}, "
                f"повторов {data['retry']}, остановлено лимитом {data['limit']}, скачиваний {data['download']}. "
                f"Входящих токенов {data['input']}, исходящих {data['output']}. "
                f"Затраты {cost:.6f}, за отчет {average}, без точной стоимости {data['unknown']}."
            )
            for event, title in (("shown", "До показа"), ("download", "До скачивания")):
                samples = times[metric][event]
                if samples:
                    self.stdout.write(
                        f"{title} — медиана {median(samples) / 1000:.2f} с, замеров {len(samples)}."
                    )
        total = sum(data["cost"] for data in counts.values())
        self.stdout.write(f"Всего за месяц {total / 10 ** 6:.6f} руб.")
