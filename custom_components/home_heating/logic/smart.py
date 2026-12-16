"""Smart heating: the target inside temperature.

The feedforward turns the target into a water temperature (the history curve for that inside
temperature, or the lookup table shifted). In this order:

1. Away (calendar): an event whose title contains the away word (default "Away") is running.
   The level depends on how long the away period is: from 14 days 14 °C, from 3 days 16 °C,
   shorter 18 °C. On the day you leave you are still home in the morning: until the leave time
   it stays at least 19 °C.
   Work (calendar): an event whose title contains the work word (default "Work"): the work level.
   The change time before the end of an away or work period the target is already normal again
   ("warming up"): the follower below then reaches normal exactly when you come home.
2. Boost to 22 °C, only below boost_max_outside (default 20 °C outside):
   - surplus: the return price is low and the solar panels are limited (Solar tab)
   - cheap: now is one of the cheapest hours of the day, or the expected solar power next hour is
     above the threshold
   - COP: the COP will be clearly lower in a few hours (colder forecast), so heat up now while
     it is still efficient
3. Otherwise the normal inside temperature (20 °C). After a boost or away period the target goes
   back to it, so the water temperature goes down again.

follow(): the target that is actually used moves in a straight line to each new target in the change
time, so the water temperature changes gradually as well.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import model as model_logic
from .curve import interpolate
from .feedforward import forecast_at

HOUR = 3600


@dataclass
class SmartInput:
    now: datetime  # local, timezone aware
    outside: float | None
    forecast: list[tuple[float, float]] | None  # [(timestamp s, °C)], recent
    model: dict | None  # learned curves (model.py)
    in_cheap_slot: bool
    solar_next_hour: float | None  # W
    events: list[tuple[datetime, datetime, str]]  # calendar events (start, end, title)
    surplus: bool = False  # low return price, the panels are limited: use the surplus (Solar tab)
    inside: float | None = None  # measured inside temperature


@dataclass
class SmartResult:
    target: float
    strategy: str  # "normal", "away", "leaving", "boost cheap", "boost solar", "boost COP"
    reason: str
    away: dict | None = None  # {"start", "end", "days", "level"}
    details: dict = field(default_factory=dict)


def away_period(events: list[tuple[datetime, datetime, str]], now: datetime, word: str) -> tuple[datetime, datetime] | None:
    """The running event with `word` in its title; when several, the longest."""
    word = (word or "away").lower()
    running = [(start, end) for start, end, title in events if word in (title or "").lower() and start <= now < end]
    return max(running, key=lambda p: p[1] - p[0]) if running else None


def away_level(days: float, s: dict) -> float:
    if days >= s["away_long_days"]:
        return s["away_long_temp"]
    if days >= s["away_mid_days"]:
        return s["away_mid_temp"]
    return s["away_short_temp"]


def _cop(model: dict, setpoint: float, outside: float) -> float | None:
    points = model_logic.table(model, "cop", setpoint)
    return interpolate(points, outside) if points else None


def _warming_up(end: datetime, now: datetime, s: dict) -> bool:
    """Within the change time before the end of a lowered period: back to normal, so the follower
    reaches normal at the end."""
    return now >= end - timedelta(hours=s["change_hours"])


def steady(state: list | None, ts: float, change_hours: float) -> bool:
    """The target has not changed for a while: the last change ended at least change_hours ago, so the house
    had time to follow it."""
    if state is None:
        return True
    start_value, to, start = state
    if start_value == to:
        return True
    return ts >= start + 2 * change_hours * HOUR


def changing(state: list | None, ts: float, change_hours: float) -> bool:
    """A change of the target is running."""
    return state is not None and state[0] != state[1] and ts < state[2] + change_hours * HOUR


def follow(state: list | None, requested: float, ts: float, change_hours: float) -> tuple[float, list]:
    """The target actually used. state = [from, to, start timestamp] of the running change.

    A new requested target starts a new straight line from the current value; it takes change_hours.
    """
    if state is None or change_hours <= 0:
        return requested, [requested, requested, ts]
    start_value, to, start = state
    progress = min(max((ts - start) / (change_hours * HOUR), 0.0), 1.0)
    current = start_value + (to - start_value) * progress
    if requested != to:
        start_value, to, start, progress = current, requested, ts, 0.0
        current = start_value
    return round(current, 3), [start_value, to, start]


def decide(inp: SmartInput, s: dict) -> SmartResult:
    normal = s["smart_normal_temp"]

    # 1. Away
    period = away_period(inp.events, inp.now, s["away_word"])
    if period:
        start, end = period
        days = (end - start).total_seconds() / 86400
        level = away_level(days, s)
        away = {"start": start.isoformat(), "end": end.isoformat(), "days": round(days, 1), "level": level}
        hour, minute = (int(p) for p in s["leave_time"].split(":")[:2])
        leave = inp.now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if s["leave_min_enabled"] and inp.now.date() == start.date() and inp.now < leave:
            target = max(level, s["leave_min_temp"])
            return SmartResult(target, "leaving", f"leaving today: at least {s['leave_min_temp']:g} °C until "
                               f"{s['leave_time']}, then {level:g} °C", away)
        if level < normal and _warming_up(end, inp.now, s):
            return SmartResult(normal, "warming up", f"back home {end:%d-%m %H:%M}: warming up from {level:g} °C", away)
        return SmartResult(level, "away", f"away {days:g} days until {end:%d-%m %H:%M}", away)

    # 1b. Work
    work = away_period(inp.events, inp.now, s["work_word"])
    if work:
        start, end = work
        level = s["work_temp"]
        info = {"start": start.isoformat(), "end": end.isoformat(), "days": 0, "level": level}
        if level < normal and _warming_up(end, inp.now, s):
            return SmartResult(normal, "warming up", f"home at {end:%H:%M}: warming up from {level:g} °C", info)
        return SmartResult(level, "work", f"at work until {end:%H:%M}", info)

    # 2. Boosts
    boost = s["boost_temp"]
    if inp.outside is not None and inp.outside >= s["boost_max_outside"]:
        return SmartResult(normal, "normal", f"no boost: {inp.outside:.1f} °C outside, from "
                           f"{s['boost_max_outside']:g} °C no boost")
    if inp.inside is not None and inp.inside >= boost:
        return SmartResult(normal, "normal", f"no boost: already {inp.inside:.1f} °C inside")
    if inp.surplus:
        return SmartResult(boost, "boost surplus", "low return price: use the solar surplus")
    if s["boost_price_enabled"] and inp.in_cheap_slot:
        return SmartResult(boost, "boost cheap", "one of the cheapest hours of the day")
    if s["boost_solar_enabled"] and inp.solar_next_hour is not None and inp.solar_next_hour > s["boost_solar_threshold"]:
        return SmartResult(boost, "boost solar", f"expected solar power {inp.solar_next_hour:.0f} W")
    if s["boost_cop_enabled"] and inp.model and inp.forecast and inp.outside is not None:
        later = forecast_at(inp.forecast, (inp.now + timedelta(hours=s["boost_cop_hours"])).timestamp())
        cop_now, cop_later = _cop(inp.model, normal, inp.outside), _cop(inp.model, normal, later)
        details = {"cop_now": cop_now, "cop_later": cop_later, "outside_later": round(later, 1)}
        if cop_now is not None and cop_later is not None and cop_now - cop_later >= s["boost_cop_drop"]:
            return SmartResult(boost, "boost COP", f"COP {cop_now:.2f} now, {cop_later:.2f} in "
                               f"{s['boost_cop_hours']:g} h ({later:.1f} °C): heat up while it is efficient",
                               details=details)
        return SmartResult(normal, "normal", "normal inside temperature", details=details)

    return SmartResult(normal, "normal", "normal inside temperature")
