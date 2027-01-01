"""Names shared by the assistant and per-account decision-source controls."""

NATIVE = "native"
LANLY109 = "lanly109"
SOURCES = (NATIVE, LANLY109)


def normalize_decision_source(value):
    value = str(value or "").strip().lower()
    return value if value in SOURCES else LANLY109


def decision_source_label(value):
    return "决策：Lanly109" if normalize_decision_source(value) == LANLY109 else "决策：内置"


def next_decision_source(value):
    return NATIVE if normalize_decision_source(value) == LANLY109 else LANLY109
