"""Presence question: "Will you be at home tomorrow?"

Each evening every person gets the question. Answers:
- yes (ja): at home tomorrow
- work (werk): away during working hours tomorrow, home in the evening
- no (nee): away tomorrow, 1 day
- no 3 / no for 3 days / nee 3: away from tomorrow, 3 days

When everybody answered away, an away period is added to the calendar: from tomorrow, for the shortest
number of days. When everybody is away or at work, a work period is added for tomorrow's working
hours. As soon as someone is at home, nothing is added.
"""

from __future__ import annotations

import re

YES = {"yes", "y", "ja", "j", "home", "thuis"}
WORK = {"work", "w", "werk", "working", "werken"}
WORK_DAY = -1  # answer value: away during working hours
NO = {"no", "n", "nee", "away", "weg"}


def people(text: str) -> list[str]:
    """Names from the settings, comma separated."""
    return [p.strip() for p in (text or "").split(",") if p.strip()]


def parse(answer) -> int | None:
    """Days away from tomorrow (0: at home, WORK_DAY: working hours), None when not understood.

    Accepts text ("yes", "no", "no 3", "no for 3 days", "nee 3 dagen") or a number of days.
    """
    if isinstance(answer, bool):
        return 0 if answer else 1
    if isinstance(answer, (int, float)):
        return max(int(answer), 0)
    text = str(answer or "").strip().lower()
    words = re.findall(r"[a-z]+", text)
    numbers = re.findall(r"\d+", text)
    if words and words[0] in YES:
        return 0
    if words and words[0] in WORK:
        return WORK_DAY
    if words and words[0] in NO:
        return max(int(numbers[0]), 1) if numbers else 1
    if numbers and not words:
        return int(numbers[0])
    return None


def all_away(answers: dict[str, int], names: list[str]) -> int | None:
    """Days everybody is away from tomorrow, or None when someone is home, at work or did not answer."""
    if not names or any(answers.get(name) in (None, 0, WORK_DAY) for name in names):
        return None
    return min(answers[name] for name in names)


def summary(answers: dict[str, int], names: list[str]) -> tuple[str, int] | None:
    """("away", days) when everybody is away, ("work", 0) when everybody is away or at work,
    None when someone is home or did not answer."""
    if not names or any(answers.get(name) in (None, 0) for name in names):
        return None
    days = all_away(answers, names)
    return ("away", days) if days else ("work", 0)


def describe(days: int) -> str:
    return "home" if days == 0 else "at work" if days == WORK_DAY else f"away {days} day(s)"
