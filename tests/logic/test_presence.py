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
    assert [b["title"] for b in presence.confirm_buttons("d", "Rick", 1)] == ["2 days", "3 days", "1 week"]
    assert [b["title"] for b in presence.confirm_buttons("d", "Rick", 2)] == ["3 days", "1 week"]
    assert presence.confirm_buttons("d", "Rick", 0) == [] and presence.confirm_buttons("d", "Rick", 7) == []
    assert presence.parse(presence.parse_action(presence.confirm_buttons("d", "Rick", 1)[2]["action"])[2]) == 7
