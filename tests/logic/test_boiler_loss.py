"""Boiler heat loss: measured periods and the fit of loss to the room and leak to the CV."""

from logic import boiler_loss as bl


def period(d_room: float, d_cv: float, to_room: float = 1.5, to_cv: float = 2.0) -> dict:
    return {"loss_w": to_room * d_room + to_cv * d_cv, "d_room": d_room, "d_cv": d_cv}


def test_cooling_to_watts() -> None:
    w = bl.window_start(0, 60.0, 20.0, 30.0)
    bl.add_sample(w, 59.5, 20.0, 30.0)
    bl.add_sample(w, 59.0, 20.0, 30.0)
    p = bl.finish(w, 2 * 3600, 59.0, 120)  # 0.5 °C/h, 120 L
    assert p["cooling"] == 0.5 and p["loss_w"] == round(0.5 * 120 * 1.163, 1)
    assert (p["d_room"], p["d_cv"]) == (39.5, 29.5)


def test_tapping_and_heating_are_left_out() -> None:
    w = bl.window_start(0, 60.0, 20.0, 30.0)
    bl.add_sample(w, 55.0, 20.0, 30.0)
    assert bl.finish(w, 2 * 3600, 52.0, 120) is None  # 4 °C/h: hot water tapped
    assert bl.finish(w, 2 * 3600, 61.0, 120) is None  # warmer: heated


def test_fit_separates_room_and_cv() -> None:
    periods = [period(40, 30), period(40, 20), period(35, 35), period(38, 10), period(42, 25), period(36, 15)]
    result = bl.fit(periods)
    assert (result["to_room"], result["to_cv"]) == (1.5, 2.0)


def test_fit_needs_enough_periods_and_variety() -> None:
    assert bl.fit([period(40, 30)])["to_cv"] is None
    same_cv = [period(40, 30), period(41, 30.5), period(39, 29.5), period(40, 30), period(40.5, 30), period(39.5, 30)]
    result = bl.fit(same_cv)
    assert result["to_cv"] == 0.0 and "hardly varied" in result["note"]


def test_leak_now_only_with_the_valve_closed() -> None:
    c = {"to_room": 1.5, "to_cv": 2.0}
    assert bl.now(c, 60, 20, 30, valve_closed=True) == {"room_w": 60, "cv_w": 60}
    assert bl.now(c, 60, 20, 30, valve_closed=False)["cv_w"] is None
