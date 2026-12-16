"""Corrections on top of the feedforward water temperature.

1. Inside correction (feedback): the feedforward curve predicts the water temperature for an inside
   temperature, but sun, people, cooking and a heat pump that runs warmer than asked make the house
   warmer or colder than that. The correction slowly integrates the difference:

       correction += gain x (target - inside) x hours        (only outside the dead band)

   limited to +/- max. It only changes while the target is steady (normal temperature, no change or
   boost running): while the target is being lowered or raised the house lags behind on purpose, and
   correcting that would only make the change slower or overshoot.

2. Rate limit: the written water temperature changes at most `rate` °C per hour, so a new weather
   forecast or a jump in the outside temperature becomes a smooth ramp instead of a step.
"""

from __future__ import annotations

MAX_STEP_H = 0.25  # longer gaps (a restart) count as this long


def inside_correction(correction: float, target: float | None, inside: float | None, hours: float,
                      steady: bool, gain: float, limit: float, dead_band: float) -> float:
    """The new correction (°C water) after `hours`."""
    if target is None or inside is None or not steady or hours <= 0:
        return max(min(correction, limit), -limit)
    error = target - inside  # positive: too cold, warmer water
    if abs(error) <= dead_band:
        return max(min(correction, limit), -limit)
    error -= dead_band if error > 0 else -dead_band
    correction += gain * error * min(hours, MAX_STEP_H)
    return max(min(correction, limit), -limit)


def rate_limit(previous: float | None, value: float, hours: float, rate: float) -> float:
    """value, but at most rate x hours away from the previous value."""
    if previous is None or rate <= 0 or hours <= 0:
        return value
    step = rate * min(hours, MAX_STEP_H)
    return max(min(value, previous + step), previous - step)
