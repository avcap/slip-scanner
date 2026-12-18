from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from slip_scanner.matching import game_key, player_key, surname_key, team_key

ET = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    "names",
    [
        ("Nikola Jokić", "Nikola Jokic", "NIKOLA JOKIC"),
        ("T.J. McConnell", "TJ McConnell"),
        ("Robert Williams III", "Robert Williams"),
        ("Jabari Smith Jr", "Jabari Smith Jr.", "Jabari Smith"),
        ("Nickeil Alexander-Walker", "Nickeil Alexander Walker"),
        ("Day'Ron Sharpe", "Day’Ron Sharpe", "DayRon Sharpe"),
        ("Nikola Đurišić", "Nikola Durisic"),
        ("Dennis Schröder", "Dennis Schroder"),
    ],
)
def test_the_same_player_spelled_differently(names):
    assert len({player_key(name) for name in names}) == 1


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Jalen Williams", "Jaylin Williams"),
        ("Cam Thomas", "Cameron Thomas"),
        ("Keegan Murray", "Kris Murray"),
        ("Hansen Yang", "Yang Hansen"),
        ("Nikola Jokić + Jamal Murray", "Nikola Jokić"),
    ],
)
def test_different_names_are_never_the_same_player(one, other):
    assert player_key(one) != player_key(other)


def test_a_short_name_keeps_an_ending_that_is_its_surname():
    assert player_key("Bones V") == "bonesv"


def test_surnames_ignore_endings():
    assert surname_key("Cameron Thomas Jr.") == surname_key("Cam Thomas")


def test_games_match_across_team_spellings_tip_times_and_home_sides():
    tip = datetime(2026, 12, 18, 3, 30, tzinfo=UTC)
    one = game_key("LA Clippers", "Portland Trail Blazers", tip, ET)
    other = game_key("Portland Trail Blazers", "Los Angeles Clippers", tip.replace(minute=40), ET)
    assert one == other
    assert str(one.day) == "2026-12-17"
    assert game_key("Los Angeles Lakers", "Portland Trail Blazers", tip, ET) != one
    assert game_key("LA Clippers", "Portland Trail Blazers", tip.replace(day=19), ET) != one


def test_every_nba_team_has_its_own_key():
    teams = """
        Atlanta Hawks, Boston Celtics, Brooklyn Nets, Charlotte Hornets, Chicago Bulls, Cleveland Cavaliers,
        Dallas Mavericks, Denver Nuggets, Detroit Pistons, Golden State Warriors, Houston Rockets,
        Indiana Pacers, LA Clippers, Los Angeles Lakers, Memphis Grizzlies, Miami Heat, Milwaukee Bucks,
        Minnesota Timberwolves, New Orleans Pelicans, New York Knicks, Oklahoma City Thunder, Orlando Magic,
        Philadelphia 76ers, Phoenix Suns, Portland Trail Blazers, Sacramento Kings, San Antonio Spurs,
        Toronto Raptors, Utah Jazz, Washington Wizards"""
    assert len({team_key(team) for team in teams.split(",")}) == 30
