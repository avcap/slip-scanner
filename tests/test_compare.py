from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count
from zoneinfo import ZoneInfo

import pytest

from slip_scanner.comparison.compare import AppPrice, BookPrice, Game, compare

ET = ZoneInfo("America/New_York")
TIP = datetime(2026, 12, 18, 0, 10, tzinfo=UTC)
NOW = datetime(2026, 12, 17, 15, tzinfo=UTC)
GAME = Game("Indiana Pacers", "Portland Trail Blazers", TIP)
OTHER_GAME = Game("Denver Nuggets", "Atlanta Hawks", TIP)
ids = count(1)


def book(seller, over, under, *, player="Deni Avdija", stat="player_points", line="25.5", **changes):
    values = {
        "snapshot_id": next(ids),
        "snapshot_at": NOW,
        "read_at": NOW,
        "priced_at": NOW,
        "source": seller,
        "seller": seller,
        "seller_name": seller.title(),
        "game": GAME,
        "player": player,
        "stat": stat,
        "line": Decimal(line),
        "over": over,
        "under": under,
    }
    return BookPrice(**(values | changes))


def app(
    over="1.1", under="0.9", *, seller="underdog", player="Deni Avdija", stat="points", line="25.5", game=GAME
):
    multipliers = [value and Decimal(value) for value in (over, under)]
    return AppPrice(1, seller, game, player, stat, Decimal(line), *multipliers)


def run(*lines):
    prices = [line for line in lines if isinstance(line, BookPrice)]
    apps = [line for line in lines if isinstance(line, AppPrice)]
    return compare(prices, apps, sport="basketball_nba", fair_book="pinnacle", timezone=ET)


def test_value_uses_the_lower_of_the_two_probabilities():
    """Baylor Scheierman under 9.5 on 2026-12-16: -113 at FanDuel, and +114/-144 at Pinnacle."""
    result = run(book("pinnacle", 114, -144), book("fanduel", -113, -113))
    under, over = result.rated
    assert (under.side, over.side, under.odds) == ("under", "over", -113)
    assert under.fair_multiplicative == pytest.approx(0.5581, abs=1e-4)
    assert under.fair_power > under.fair_multiplicative
    assert under.value == pytest.approx(under.fair_multiplicative * (1 + 100 / 113) - 1)
    assert over.fair_power < over.fair_multiplicative
    assert over.value == pytest.approx(over.fair_power * (1 + 100 / 113) - 1)


def test_a_bet_at_the_same_price_as_the_fair_book_is_never_worth_taking():
    assert all(bet.value < 0 for bet in run(book("pinnacle", -110, -110), book("fanduel", -110, -110)).rated)


def test_different_lines_are_listed_without_a_value():
    result = run(book("pinnacle", -115, -105, line="21.5"), book("fanduel", -110, -110, line="22.5"))
    [gap] = result.different_lines
    assert (result.rated, gap.offer.line, gap.fair[0].line) == ([], Decimal("22.5"), Decimal("21.5"))


def test_any_of_the_fair_books_lines_can_match():
    fair = [book("pinnacle", -115, -105, line="21.5"), book("pinnacle", 120, -150, line="22.5")]
    result = run(*fair, book("fanduel", -110, -110, line="22.5"))
    assert {bet.fair.snapshot_id for bet in result.rated} == {fair[1].snapshot_id}
    assert result.different_lines == []


def test_only_priced_sides_are_rated():
    [bet] = run(book("pinnacle", -110, -110), book("fanduel", None, 105)).rated
    assert bet.side == "under"


def test_the_fair_book_needs_both_sides():
    result = run(book("pinnacle", -110, None), book("fanduel", -110, -110))
    assert (result.rated, result.unmatched, result.stats_without_fair_price) == ([], [], 1)


def test_a_stat_the_fair_book_does_not_price():
    result = run(book("pinnacle", -110, -110), book("fanduel", -110, -110, stat="player_assists"))
    assert (result.rated, result.unmatched, result.stats_without_fair_price) == ([], [], 1)


def test_players_match_by_name_within_their_game():
    fair = book("pinnacle", -110, -110, player="Robert Williams")
    assert len(run(fair, book("fanduel", -110, -110, player="Robert Williams III")).rated) == 2
    elsewhere = run(fair, book("fanduel", -110, -110, player="Robert Williams", game=OTHER_GAME))
    assert (elsewhere.rated, elsewhere.games_without_fair_price) == ([], [OTHER_GAME])


def test_names_that_do_not_match_are_listed_once_with_similar_ones():
    fair = [book("pinnacle", -110, -110, player=name) for name in ("Cameron Thomas", "Ja Morant")]
    offers = [
        book("fanduel", -110, -110, player="Cam Thomas"),
        book("fanduel", -110, -110, player="Cam Thomas", stat="player_assists"),
        book("fanduel", -110, -110, player="Kris Murray"),
    ]
    result = run(*fair, *offers)
    assert [(name.player, name.similar) for name in result.unmatched] == [
        ("Cam Thomas", ("Cameron Thomas",)),
        ("Kris Murray", ()),
    ]
    assert result.rated == []


def test_two_spellings_at_one_source_that_could_be_two_players_are_left_out():
    result = run(
        book("pinnacle", -110, -110, player="Gary Payton"),
        book("fanduel", -110, -110, player="Gary Payton II"),
        book("fanduel", -110, -110, player="Gary Payton"),
    )
    assert result.rated == []
    assert [(name.source, name.players) for name in result.ambiguous] == [
        ("fanduel", ("Gary Payton", "Gary Payton II"))
    ]


def test_a_book_read_from_two_places_counts_once_at_its_newest_price():
    old = book("pinnacle", -150, 120, source="pinnacle", priced_at=NOW - timedelta(minutes=14))
    new = book("pinnacle", -110, -110, source="the_odds_api", line="24.5")
    result = run(old, new, book("fanduel", -110, -110, line="24.5"))
    assert {bet.fair.source for bet in result.rated} == {"the_odds_api"}
    assert run(old, new, book("fanduel", -110, -110)).rated == []


def test_a_game_read_twice_in_one_run_is_rated_once():
    later = NOW + timedelta(seconds=30)
    offers = [book("fanduel", -110, -110), book("fanduel", -105, -115, read_at=later, priced_at=later)]
    result = run(book("pinnacle", -110, -110), *offers)
    assert {bet.price.snapshot_id for bet in result.rated} == {offers[1].snapshot_id}
    assert len(result.rated) == 2


def test_app_lines_get_a_chance_but_no_value():
    """Their payouts are not verified, so they can never be flagged."""
    result = run(book("pinnacle", 114, -144), app(), app(None, None, seller="prizepicks", stat="Points"))
    assert result.rated == []
    for chance in result.app_chances:
        assert chance.under == pytest.approx(0.5581, abs=1e-4)
        assert chance.over + chance.under < 1
    assert [chance.line.source for chance in result.app_chances] == ["underdog", "prizepicks"]


def test_other_app_lines():
    result = run(
        book("pinnacle", -110, -110),
        app(line="24.5"),
        app(stat="double_doubles"),
        app(stat="period_1_points"),
        app(stat="Points (Combo)", player="Deni Avdija + Ja Morant"),
        app(game=None),
    )
    assert (result.app_chances, len(result.different_lines), result.unmatched) == ([], 1, [])


@pytest.mark.parametrize(
    ("app_stat", "book_stat"),
    [
        ("three_points_made", "player_threes"),
        ("steals", "player_steals"),
        ("blocks", "player_blocks"),
        ("pts_rebs", "player_points_rebounds"),
        ("pts_asts", "player_points_assists"),
        ("rebs_asts", "player_rebounds_assists"),
    ],
)
def test_underdogs_other_stats_are_rated_by_the_same_stat_at_a_book(app_stat, book_stat):
    def rate(*others):
        prices = [book("fanduel", 114, -144, stat=book_stat), *others]
        return compare(prices, [app(stat=app_stat)], sport="basketball_nba", fair_book="fanduel", timezone=ET)

    [chance] = rate(book("fanduel", -200, 150)).app_chances
    assert chance.under == pytest.approx(0.5581, abs=1e-4)
    # Never by another stat's price, or by the same stat at another number.
    assert rate().different_lines == []
    assert (
        compare(
            [book("fanduel", 114, -144, stat=book_stat, line="24.5")],
            [app(stat=app_stat)],
            sport="basketball_nba",
            fair_book="fanduel",
            timezone=ET,
        ).app_chances
        == []
    )
    assert (
        compare(
            [book("fanduel", 114, -144)],
            [app(stat=app_stat)],
            sport="basketball_nba",
            fair_book="fanduel",
            timezone=ET,
        ).app_chances
        == []
    )


def test_nothing_to_compare():
    result = run()
    assert (result.rated, result.different_lines, result.games_without_fair_price) == ([], [], [])
