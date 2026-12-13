"""Boiler heat loss: how much heat the boiler loses to the room and leaks into the CV water.

While the element is off, the valve to the CV is closed and nobody taps hot water, the boiler only
cools down. The heat it loses goes two ways:

    loss (W) = to_room × (boiler − room) + to_cv × (boiler − CV water)

to_room is the insulation (W per °C), to_cv the leak through the closed valve or the heat exchanger
(W per °C). The loss itself follows from how fast the boiler cools down:

    loss (W) = cooling (°C/h) × volume (L) × 1.163 (Wh per litre per °C)

Each measured period (WINDOW_H hours) gives one loss with its two temperature differences. With periods
at different CV temperatures, a least squares fit separates the two coefficients.

Tapping hot water makes the boiler cool down fast: such periods are left out (faster than MAX_COOLING),
as are periods in which it got warmer (the element or the heat pump heated it).
"""

from __future__ import annotations

WH_PER_LITRE_K = 1.163  # water: 4186 J/(kg·K) / 3600
WINDOW_H = 2.0  # one measured period: long enough for the 0.1 °C resolution of the sensor
MAX_COOLING = 2.0  # °C/h: faster means hot water was tapped
MIN_COOLING = -0.1  # °C/h: warmer than this means it was heated
MAX_PERIODS = 400  # about a month of nights
MIN_PERIODS = 6
MIN_SPREAD = 3.0  # °C: the CV difference must vary this much to tell the two apart


def window_start(ts: float, boiler: float, room: float, cv: float) -> dict:
    """A new measured period, with its first sample."""
    window = {"start": ts, "boiler_start": boiler, "room_sum": 0.0, "cv_sum": 0.0, "samples": 0}
    add_sample(window, boiler, room, cv)
    return window


def add_sample(window: dict, boiler: float, room: float, cv: float) -> None:
    window["room_sum"] += boiler - room
    window["cv_sum"] += boiler - cv
    window["samples"] += 1


def finish(window: dict, ts: float, boiler: float, volume_l: float) -> dict | None:
    """The measured period as {loss_w, d_room, d_cv, cooling}, None when hot water was tapped or it was heated."""
    hours = (ts - window["start"]) / 3600
    if hours <= 0 or not window["samples"]:
        return None
    cooling = (window["boiler_start"] - boiler) / hours
    if not MIN_COOLING <= cooling <= MAX_COOLING:
        return None
    return {"loss_w": round(max(cooling, 0.0) * volume_l * WH_PER_LITRE_K, 1),
            "d_room": round(window["room_sum"] / window["samples"], 2),
            "d_cv": round(window["cv_sum"] / window["samples"], 2),
            "cooling": round(cooling, 3), "end": ts}


def fit(periods: list[dict]) -> dict:
    """Least squares without intercept: loss = to_room × d_room + to_cv × d_cv, both at least 0.

    Returns {to_room, to_cv, periods, note}; the coefficients are None until there are enough periods.
    """
    n = len(periods)
    result = {"to_room": None, "to_cv": None, "periods": n, "note": None}
    if n < MIN_PERIODS:
        result["note"] = f"{n} of {MIN_PERIODS} measured periods (element off, valve closed, no hot water tapped)"
        return result
    x1 = [p["d_room"] for p in periods]
    x2 = [p["d_cv"] for p in periods]
    y = [p["loss_w"] for p in periods]
    s11 = sum(a * a for a in x1)
    s22 = sum(b * b for b in x2)
    s12 = sum(a * b for a, b in zip(x1, x2, strict=True))
    s1y = sum(a * c for a, c in zip(x1, y, strict=True))
    s2y = sum(b * c for b, c in zip(x2, y, strict=True))
    det = s11 * s22 - s12 * s12
    spread = max(x2) - min(x2)
    a = b = None
    if det > 1e-9 and spread >= MIN_SPREAD:
        a, b = (s1y * s22 - s2y * s12) / det, (s2y * s11 - s1y * s12) / det
    if a is None or a < 0 or b < 0:
        # one coefficient only: the other is 0 (or cannot be told apart yet)
        only_room = s1y / s11 if s11 else 0.0
        only_cv = s2y / s22 if s22 else 0.0
        err_room = sum((c - only_room * p) ** 2 for p, c in zip(x1, y, strict=True))
        err_cv = sum((c - only_cv * p) ** 2 for p, c in zip(x2, y, strict=True))
        if spread < MIN_SPREAD:
            a, b = max(only_room, 0.0), 0.0
            result["note"] = ("the CV temperature hardly varied yet: everything counted as loss to the room; the "
                              "leak to the CV follows when the CV temperature differs more")
        elif err_cv < err_room:
            a, b = 0.0, max(only_cv, 0.0)
        else:
            a, b = max(only_room, 0.0), 0.0
    result["to_room"], result["to_cv"] = round(a, 2), round(b, 2)
    return result


def now(coefficients: dict, boiler: float | None, room: float | None, cv: float | None,
        valve_closed: bool) -> dict:
    """The loss right now in W: to the room, and into the CV water (only while the valve is closed:
    when it is open the heat pump heats the boiler on purpose)."""
    to_room, to_cv = coefficients.get("to_room"), coefficients.get("to_cv")
    room_w = cv_w = None
    if to_room is not None and boiler is not None and room is not None:
        room_w = round(max(to_room * (boiler - room), 0.0))
    if to_cv is not None and boiler is not None and cv is not None and valve_closed:
        cv_w = round(to_cv * (boiler - cv))  # negative: the CV warms the boiler (it is warmer)
    return {"room_w": room_w, "cv_w": cv_w}
