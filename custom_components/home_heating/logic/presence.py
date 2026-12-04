"""Presence question: "Will you be at home tomorrow?"

Each evening every person gets the question. Answers:
- yes (ja): at home tomorrow
- no (nee): away tomorrow, 1 day
- no 3 / no for 3 days / nee 3: away from tomorrow, 3 days

When everybody answered that they are away, an away period is added to the calendar: from tomorrow,
for the shortest number of days of the answers. As soon as someone is at home, nobody is away.
"""

from __future__ import annotations

import re

YES = {"yes", "y", "ja", "j", "home", "thuis"}
NO = {"no", "n", "nee", "away", "weg"}


def people(text: str) -> list[str]:
    """Names from the settings, comma separated."""
    return [p.strip() for p in (text or "").split(",") if p.strip()]


def parse(answer) -> int | None:
    """Days away from tomorrow (0: at home), None when the answer is not understood.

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
    if words and words[0] in NO:
        return max(int(numbers[0]), 1) if numbers else 1
    if numbers and not words:
        return int(numbers[0])
    return None


def all_away(answers: dict[str, int], names: list[str]) -> int | None:
    """Days everybody is away from tomorrow, or None when someone is home or did not answer."""
    if not names or any(answers.get(name) in (None, 0) for name in names):
        return None
    return min(answers[name] for name in names)
