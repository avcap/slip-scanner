"""What the collector just read, as the prices the comparison works with."""

from collections.abc import Iterable
from datetime import datetime

from slip_scanner.collector.board import BoardResult
from slip_scanner.collector.collect import SourceResult
from slip_scanner.collector.provider import ScheduledGame
from slip_scanner.comparison.compare import AppPrice, BookPrice, Game


def book_prices(results: Iterable[SourceResult]) -> list[BookPrice]:
    return [
        BookPrice(
            snapshot_id=price.snapshot_id,
            snapshot_at=price.snapshot_at,
            read_at=price.read_at,
            priced_at=price.quote.updated_at or price.read_at,
            source=result.source,
            seller=price.quote.book_key,
            seller_name=price.quote.book_name,
            game=_game(price.game),
            player=price.quote.player,
            stat=price.quote.market,
            line=price.quote.line,
            over=price.quote.over_price,
            under=price.quote.under_price,
        )
        for result in results
        for price in result.prices
    ]


def app_prices(boards: Iterable[BoardResult], until: datetime | None = None) -> list[AppPrice]:
    """Every line, or only those of games that start by then."""
    return [
        AppPrice(
            row_id=board.row_ids[line],
            source=board.app,
            game=_game(line.game) if line.game else None,
            player=line.player,
            stat=line.stat,
            line=line.line,
            over_multiplier=line.over_multiplier,
            under_multiplier=line.under_multiplier,
        )
        for board in boards
        for line in board.lines
        if until is None or line.game is None or line.game.starts_at <= until
    ]


def _game(game: ScheduledGame) -> Game:
    return Game(game.home_team, game.away_team, game.starts_at)
