"""Synthetic model replies for schema tests and no-charge deployment verification."""


def proposal(metric="participants", **changes):
    return {
        "intent": "report", "metric": metric, "period": "", "boundary": "",
        "measure": "", "group_by": [], "conditions": [], "base": "", "clear": [], **changes,
    }


def condition(field, operation, *text, scope="selection"):
    return {"field": field, "operation": operation, "text": list(text), "scope": scope}


def pilot_examples():
    # Dec 28 trace retained only enumerated fields and verbatim quotations.
    # "?" stands for discarded nonliteral evidence. No clear operations were recorded.
    from scripts.benchmark_report_assistant_dev import PILOT

    replies = [
        proposal(group_by=["city"], conditions=[condition("city", "present", "?")]),
        proposal(measure="", conditions=[condition("team", "with", "с командой")]),
        proposal(measure="share", conditions=[
            condition("city", "in", "Москвы", "Казани", scope="base"),
            condition("team", "without", "без команды"),
        ]),
        proposal("registrations", period="четвертый квартал 2025 года"),
        proposal("submissions", period="2025 год", conditions=[condition("original_case", "unknown", "?")]),
    ]
    expected = [
        {"total": 88, "rows": [["Москва", 76], ["Казань", 12]]},
        {"total": 61, "rows": [["Москва", 61]]},
        {"total": 27, "base_total": 88, "share": 30.7, "presentation": "file"},
        {"total": 95, "period": "01.10.2025 – 31.12.2025 (МСК)", "presentation": "file"},
        {"total": 8, "period": "01.01.2025 – 31.12.2025 (МСК)"},
    ]
    for (_, (question, prior)), reply, want in zip(PILOT, replies, expected, strict=True):
        reply.update(base="all", measure=reply["measure"] if prior or reply["measure"] else "count")
        yield question, bool(prior), reply, want
