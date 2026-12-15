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
from datetime import date as Date
from datetime import timedelta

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


# ----------------------------------------------------------------------------- Home Assistant app

ACTION_PREFIX = "HOME_HEATING_PRESENCE"
EXTRA_DAYS = (2, 3, 7, 14, 21, 28)  # buttons after "no": longer away (the next two)
HOME = "home"  # button answer: back home today, also days later


def name_map(text: str) -> dict[str, str]:
    """"Rick: input_boolean.tomorrow_home_rick, Anna: ..." -> {"Rick": "input_boolean.tomorrow_home_rick", ...}"""
    result = {}
    for part in (text or "").split(","):
        name, _, entity = part.partition(":")
        if name.strip() and entity.strip():
            result[name.strip()] = entity.strip()
    return result


def home_switch(days: int | None) -> bool:
    """State of a person's 'home tomorrow' switch: on unless away (no answer counts as home, work is home in
    the evening)."""
    return days is None or days in (0, WORK_DAY)


def switch_answer(on: bool) -> int:
    """The answer for a switch the person changed: on = home (yes), off = away for one day (no)."""
    return 0 if on else 1


def phones(text: str) -> dict[str, str]:
    """Per person the notify action of the Home Assistant app.

    "Rick: notify.mobile_app_pixel_8, Anna: mobile_app_s23" -> {"Rick": "notify.mobile_app_pixel_8", ...}
    """
    result = {}
    for part in (text or "").split(","):
        name, _, service = part.partition(":")
        name, service = name.strip(), service.strip()
        if name and service:
            result[name] = service if "." in service else f"notify.{service}"
    return result


def action_id(date: str, name: str, answer: str) -> str:
    """The button's action, sent back by the app when it is tapped."""
    return f"{ACTION_PREFIX}|{date}|{name}|{answer}"


def parse_action(action) -> tuple[str, str, str] | None:
    """(date, name, answer) from a tapped button, None when it is not ours."""
    parts = str(action or "").split("|")
    if len(parts) != 4 or parts[0] != ACTION_PREFIX:
        return None
    return parts[1], parts[2], parts[3]


def question_buttons(date: str, name: str) -> list[dict]:
    """Yes / Work / No (Android shows at most three buttons)."""
    return [{"action": action_id(date, name, answer), "title": title}
            for answer, title in (("yes", "Yes"), ("work", "Work"), ("no", "No"))]


def days_title(days: int) -> str:
    return f"{days // 7} week{'s' if days > 7 else ''}" if days % 7 == 0 else f"{days} days"


def confirm_buttons(date: str, name: str, days: int) -> list[dict]:
    """After an away answer: the next two longer periods, and 'Home today' for coming back early."""
    if days < 1:
        return []
    longer = [{"action": action_id(date, name, f"no {d}"), "title": days_title(d)} for d in EXTRA_DAYS if d > days][:2]
    return [*longer, {"action": action_id(date, name, HOME), "title": "Home today"}]


def confirm_text(days: int) -> str:
    if days == 0:
        return "Home tomorrow ✓"
    if days == WORK_DAY:
        return "At work tomorrow, home in the evening ✓"
    away = "Away tomorrow" if days == 1 else f"Away {days} days from tomorrow"
    return (f"{away} ✓ You are not asked again until the last evening. Longer away, or back early? Tap below "
            "(also later).")


def notification_tag(name: str) -> str:
    """The same tag for question and confirmation: the confirmation replaces the question."""
    return "home_heating_presence_" + re.sub(r"\W+", "_", name.lower())


def last_away_day(date: str, days: int) -> str:
    """The last day away: 'no 3' from 2026-12-14 is away 14, 15 and 16 December."""
    return (Date.fromisoformat(date) + timedelta(days=days - 1)).isoformat()


def still_away(until: str | None, date: str) -> int | None:
    """Days a person is still away from `date` by an earlier answer, None when not away that day."""
    if not until or until < date:
        return None
    return (Date.fromisoformat(until) - Date.fromisoformat(date)).days + 1
