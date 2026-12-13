"""Learning mode: variants, alternating days, the score and the best variant, the export."""

from datetime import date, timedelta

from logic.learning import enabled, plan_day, score, to_csv, useful, variants
from settings import defaults

S = {**defaults(), "learn_enabled": True}


def record(day: str, exp: dict | None, cost_per_dd: float, outside=5.0, inside=20.0, lowered_h=8.0, returns=(20.0,),
           starts=5, short=0):
    """A logged day: 24 hours, 12 degree days (limit 17 °C)."""
    dd = 17 - outside
    seconds = 86400
    return {
        "date": day, "total_s": seconds, "normal_s": seconds - lowered_h * 3600, "lowered_s": lowered_h * 3600,
        "boost_s": 0, "kwh": cost_per_dd * dd / 0.3, "cost": cost_per_dd * dd, "starts": starts,
        "short_cycles": short, "run_s": 12 * 3600,
        "outside_sum": outside * seconds, "outside_s": seconds,
        "inside_sum": (inside or 0) * seconds, "inside_s": seconds if inside is not None else 0,
        "inside_normal_sum": (inside or 0) * seconds, "inside_normal_s": seconds if inside is not None else 0,
        "returns": list(returns) if inside is not None else [], "settings": {"smart_normal_temp": 20},
        "experiment": exp,
    }


def test_variants_around_the_current_setting():
    level = variants("level", S)
    assert [v["label"] for v in level] == ["-1 °C", "as set", "+1 °C", "not lowering"]
    assert level[0]["set"] == {"work_temp": 17, "away_short_temp": 17, "away_mid_temp": 15, "away_long_temp": 13}
    assert [v["current"] for v in level] == [False, True, False, False] and level[1]["set"] == {}
    assert [v["label"] for v in variants("change", S)] == ["2 h", "3 h (as set)", "4 h"]
    assert [v["set"] for v in variants("change", {**S, "change_hours": 1})] == [{"change_hours": 0.5}, {}, {"change_hours": 2}]
    assert [v["label"] for v in variants("boost", S)] == ["no boosts", "as set", "boost 23 °C"]
    assert [v["label"] for v in variants("curve", S)] == ["offset -1 °C", "offset +0 °C (as set)", "offset +1 °C"]
    # work 19 °C: one higher is the same as not lowering
    assert [v["label"] for v in variants("level", {**S, **dict.fromkeys(
        ["work_temp", "away_short_temp", "away_mid_temp", "away_long_temp"], 19)})] == ["-1 °C", "as set", "+1 °C"]


def test_only_checked_items_with_learning_on():
    assert enabled(S) == ["level", "change", "boost", "curve"]
    assert enabled({**S, "learn_enabled": False}) == []
    assert enabled({**S, "learn_level": False, "learn_boost": False}) == ["change", "curve"]
    no_boosts = {**S, "boost_price_enabled": False, "boost_solar_enabled": False, "boost_cop_enabled": False}
    assert "boost" not in enabled(no_boosts)  # nothing to compare


def test_days_alternate_and_the_cheapest_warm_variant_wins():
    s = {**S, "learn_level": False, "learn_boost": False, "learn_curve": False, "learn_days": 3}
    cost = {"2 h": 0.09, "3 h (as set)": 0.10, "4 h": 0.11}  # € per degree day
    state, days, labels, finished = {}, [], [], None
    start = date(2026, 12, 1)
    for i in range(12):
        today = (start + timedelta(days=i)).isoformat()
        state, exp, finished = plan_day(state, days, s, today)
        if finished:
            break
        exp["whole_day"] = True
        labels.append(exp["label"])
        days.append(record(today, exp, cost[exp["label"]]))
    assert labels[:3] == ["2 h", "3 h (as set)", "4 h"] and len(labels) == 9  # alternating, 3 useful days each
    # € 1.08 + 5 starts x € 0.10 = € 1.58 per 12 degree days, against € 1.70: 7 % lower
    assert finished["best"] == "2 h" and finished["reason"] == "7% cheaper than the current setting (electricity and starts)"
    row = next(v for v in finished["variants"] if v["label"] == "2 h")
    assert row["useful_days"] == 3 and row["cost_per_degree_day"] == 0.09 and row["comfort"] == 1.0
    assert row["set"] == {"change_hours": 2} and row["starts_per_day"] == 5
    assert state == {"param": "change", "run": "2026-12-10"}  # the only item: starts again


def test_cold_variant_is_not_chosen_and_small_gains_keep_the_setting():
    s = {**S, "learn_days": 1}
    run = "2026-12-01"
    exp = lambda label: {"param": "curve", "run": run, "label": label, "set": {}, "whole_day": True}  # noqa: E731
    days = [record("2026-12-01", exp("offset -1 °C"), 0.08, inside=19.5),  # cheapest but too cold
            record("2026-12-02", exp("offset +0 °C (as set)"), 0.10),
            record("2026-12-03", exp("offset +1 °C"), 0.099)]
    result = score("curve", run, days, s)
    assert result["best"] == "offset +0 °C (as set)" and "only 1% cheaper" in result["reason"]
    days[0] = record("2026-12-01", exp("offset -1 °C"), 0.08, inside=None)
    days[1] = record("2026-12-02", exp("offset +0 °C (as set)"), 0.10, inside=None)
    days[2] = record("2026-12-03", exp("offset +1 °C"), 0.10, inside=None)
    assert score("curve", run, days, s)["best"] is None  # comfort unknown without an inside temperature


def test_useful_days():
    exp = {"param": "level", "run": "x", "label": "as set", "set": {}, "whole_day": True}
    assert useful(record("2026-12-01", exp, 0.1), "level")
    assert not useful(record("2026-12-01", exp, 0.1, lowered_h=0), "level")  # no work or away period
    assert useful(record("2026-12-01", {**exp, "param": "curve"}, 0.1, lowered_h=0), "curve")
    assert not useful(record("2026-12-01", exp, 0.1, outside=15), "level")  # mild: 2 degree days
    assert not useful(record("2026-12-01", {**exp, "whole_day": False}, 0.1), "level")  # started during the day
    assert not useful(record("2026-12-01", {**exp, "stopped": True}, 0.1), "level")


def test_csv_with_the_settings_used():
    exp = {"param": "change", "run": "x", "label": "2 h", "set": {"change_hours": 2}, "whole_day": True}
    day = record("2026-12-01", exp, 0.1)
    day["settings"] = {**day["settings"], "change_hours": 2}
    lines = to_csv([day], S).splitlines()
    header = lines[0].split(",")
    values = dict(zip(header, lines[1].split(","), strict=True))
    assert values["date"] == "2026-12-01" and values["degree_days"] == "12.0" and values["cost"] == "1.2"
    assert values["variant"] == "2 h" and values["useful"] == "True" and values["warm_on_time"] == "True"
    assert values["change_hours"] == "2" and values["smart_normal_temp"] == "20"


def test_cycling_variant_loses():
    s = {**S, "learn_days": 2}
    run = "2026-12-01"
    exp = lambda label: {"param": "curve", "run": run, "label": label, "set": {}, "whole_day": True}  # noqa: E731
    days = []
    for i, (label, cost, starts, short) in enumerate([
            ("offset -1 °C", 0.08, 12, 0), ("offset -1 °C", 0.08, 12, 0),   # cheapest, but 12 starts a day
            ("offset +0 °C (as set)", 0.10, 4, 0), ("offset +0 °C (as set)", 0.10, 4, 0),
            ("offset +1 °C", 0.095, 3, 1), ("offset +1 °C", 0.095, 3, 1)]):  # short cycles
        days.append(record(f"2026-12-{i + 1:02d}", exp(label), cost, starts=starts, short=short))
    result = score("curve", run, days, s)
    rows = {r["label"]: r for r in result["variants"]}
    assert rows["offset -1 °C"]["calm"] == 0 and rows["offset +1 °C"]["short_per_day"] == 1
    assert rows["offset -1 °C"]["score_per_degree_day"] == 0.18  # (0.96 + 12 x 0.10) / 12
    assert result["best"] == "offset +0 °C (as set)"
    # without the hard limit the cost per start still decides: 12 starts cost more than they save
    loose = score("curve", run, days, {**s, "learn_max_starts": 20})
    assert loose["best"] == "offset +0 °C (as set)"
    # every variant cycles: nothing is chosen
    assert score("curve", run, days, {**s, "learn_max_starts": 2})["reason"] == "every variant that was warm enough cycled too often"
