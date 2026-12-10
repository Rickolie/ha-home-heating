"""Solar limit: no export while exporting costs money.

On a dynamic contract the export is paid at the return price: about the bare market price (without
energy tax and VAT) plus a small markup. When it is below the threshold, exporting costs money (or
earns almost nothing), even when the price you pay for using electricity is still positive.

While the return price is low, in this order:
1. Boiler: the element heats the boiler up to the set temperature (Boiler tab must be on).
2. Battery: wait until the home battery is charged to the set state of charge; until then it takes
   the surplus itself.
3. Heat pump: boost to the boost inside temperature (Smart heating must be on).
4. Limit the inverter so the export is about the set small value (a little export is cheaper than
   importing at the full price). Only every cycle (default 15 minutes): each change is written to
   the inverter, and fewer writes are better for the inverter and its memory.
When the return price is above the threshold again: back to 100 %, at once or at the next cycle.

New limit = what the panels deliver now + what goes to the grid now - the export to aim for:
  limit W = solar W - export W + aim W     (export W = power to the grid, negative = import)
as a percentage of the rated power of the inverter.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class SolarInput:
    price: float | None  # return price, € per kWh
    grid_import: float | None  # W, positive = import, negative = export
    solar_power: float | None  # W, what the panels deliver now
    current_limit: float | None  # %, the inverter setting now
    boiler_temp: float | None
    boiler_controlled: bool  # the Boiler tab controls the element
    soc: float | None  # home battery state of charge, %
    due: bool  # a new cycle: the limit may change


@dataclass
class SolarResult:
    low_price: bool = False
    stage: str = "off"  # "off", "normal", "boiler", "battery", "limit"
    reason: str = ""
    boiler: bool = False  # heat the boiler with the surplus
    boost: bool = False  # boost the heat pump with the surplus
    limit: float | None = None  # % to write, None: leave as it is
    limit_w: float | None = None


def _clamp(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def decide(inp: SolarInput, s: dict) -> SolarResult:
    if not s["solar_enabled"]:
        return SolarResult(reason="off")
    full = 100
    if inp.price is None:
        return SolarResult(stage="normal", reason="no return price: full power", limit=full)
    threshold = s["solar_price_below"]
    if inp.price >= threshold:
        # back to full power, at once or at the next cycle
        limit = full if s["solar_restore_now"] or inp.due else None
        return SolarResult(stage="normal", reason=f"return price € {inp.price:.3f} ≥ € {threshold:.3f}: full power",
                           limit=limit)

    r = SolarResult(low_price=True, reason=f"return price € {inp.price:.3f} < € {threshold:.3f}")
    # 1. Boiler
    boiler_cold = (s["solar_boiler"] and inp.boiler_controlled and inp.boiler_temp is not None
                   and inp.boiler_temp < s["solar_boiler_temp"])
    r.boiler = bool(s["solar_boiler"] and inp.boiler_controlled)  # keeps heating up to the temperature
    if boiler_cold:
        r.stage, r.limit = "boiler", full
        r.reason += f": heating the boiler to {s['solar_boiler_temp']:g} °C first"
        return r
    # 2. Battery
    if s["solar_battery"] and (inp.soc is None or inp.soc < s["solar_battery_soc"]):
        r.stage, r.limit = "battery", full
        r.reason += (": battery state of charge unknown, not limiting" if inp.soc is None
                     else f": the battery charges first ({inp.soc:.0f} % of {s['solar_battery_soc']:g} %)")
        return r
    # 3. Heat pump boost, 4. limit the export
    r.boost = s["solar_boost"]
    r.stage = "limit"
    rated = s["solar_rated_power"]
    if not rated:
        r.reason += ": set the rated power of the inverter"
        return r
    if not inp.due:
        r.reason += ": limiting, next change at the next cycle"
        return r
    solar = inp.solar_power
    if solar is None and inp.current_limit is not None:
        solar = inp.current_limit / 100 * rated  # no solar power sensor: assume it delivers the limit
    if solar is None or inp.grid_import is None:
        r.reason += ": solar or grid power unavailable, not changing the limit"
        return r
    export = -inp.grid_import
    watts = _clamp(solar - export + s["solar_target_export"], s["solar_min_limit"] / 100 * rated, rated)
    r.limit = round(watts / rated * 100)
    r.limit_w = round(r.limit / 100 * rated)
    r.reason += f": limit {r.limit:g} % ({r.limit_w:g} W), solar {solar:.0f} W, export {export:.0f} W"
    return r
