import re

STOP_PATTERNS = [
    r"停止",
    r"停下",
    r"别动",
    r"急停",
    r"\bstop\b",
    r"\bemergency stop\b",
    r"\be-stop\b",
    r"\bhalt\b",
]

CONFIRM_PATTERNS = [
    r"确认",
    r"确认执行",
    r"开始执行",
    r"\bconfirm\b",
    r"\bconfirm execution\b",
    r"\bexecute it\b",
    r"\bproceed\b",
]

CANCEL_PATTERNS = [
    r"取消",
    r"不要执行",
    r"算了",
    r"\bcancel\b",
    r"\bdo not execute\b",
    r"\bdon't execute\b",
    r"\babort\b",
]


def matches(text, patterns):
    normalized = text.strip().lower()

    return any(
        re.search(pattern, normalized)
        for pattern in patterns
    )


def is_stop_command(text):
    return matches(text, STOP_PATTERNS)


def is_confirmation(text):
    return matches(text, CONFIRM_PATTERNS)


def is_cancellation(text):
    return matches(text, CANCEL_PATTERNS)