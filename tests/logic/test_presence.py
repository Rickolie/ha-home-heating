"""Presence question with buttons in the Home Assistant app."""

from logic import presence


def test_phones_per_person() -> None:
    assert presence.phones("Rick: notify.mobile_app_pixel_8, Anna: mobile_app_s23, bad") == {
        "Rick": "notify.mobile_app_pixel_8", "Anna": "notify.mobile_app_s23"}


def test_buttons_round_trip() -> None:
    buttons = presence.question_buttons("2026-12-14", "Rick")
    assert [b["title"] for b in buttons] == ["Yes", "Work", "No"]
    date, name, answer = presence.parse_action(buttons[2]["action"])
    assert (date, name, presence.parse(answer)) == ("2026-12-14", "Rick", 1)
    assert presence.parse_action("OTHER_ACTION") is None


def test_longer_away_buttons() -> None:
    titles = lambda days: [b["title"] for b in presence.confirm_buttons("d", "Rick", days)]
    assert titles(1) == ["2 days", "3 days", "Home today"]
    assert titles(3) == ["1 week", "2 weeks", "Home today"]
    assert titles(21) == ["4 weeks", "Home today"] and titles(28) == ["Home today"]
    assert presence.confirm_buttons("d", "Rick", 0) == []
    assert presence.parse(presence.parse_action(presence.confirm_buttons("d", "Rick", 7)[1]["action"])[2]) == 21
    assert presence.parse_action(presence.confirm_buttons("d", "Rick", 1)[2]["action"])[2] == presence.HOME


def test_away_by_an_earlier_answer() -> None:
    until = presence.last_away_day("2026-12-14", 3)
    assert until == "2026-12-16"
    assert presence.still_away(until, "2026-12-15") == 2
    assert presence.still_away(until, "2026-12-16") == 1
    assert presence.still_away(until, "2026-12-17") is None and presence.still_away(None, "2026-12-15") is None
