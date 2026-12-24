"""The savings plan's story on recorded prices, for the suites that tell it.

One pretend payday, a first bet, its payout, and a second bet the winnings help
pay for. The market prices, the payday and the result are all recorded in
``tests/fixtures/books/savings_story``; the AI's votes are a recorded reply.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from tests.scheduler.test_paper_intent_barriers import (
    FIXED_NOW_EPOCH_S,
    REPO_ROOT,
    SHIPPED_CASSETTE,
    _finding_research_tools,
    _NearCertainVoteTransport,
    _write_track_records,
)
from windbreak.config.schema import (
    CapitalConfig,
    CorrelationConfig,
    CorrelationTagConfig,
    OpsConfig,
    SavingsConfig,
    ScreenerConfig,
    WindbreakConfig,
)
from windbreak.scheduler.loop import build_paper_deps

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.alerts import AlertDispatcher
    from windbreak.connector.live import MarketDataSource
    from windbreak.scheduler.loop import PaperTickDeps

#: The recorded books, payday and result the story runs on.
STORY_BOOKS: Final = REPO_ROOT / "tests" / "fixtures" / "books" / "savings_story"

#: The market the first bet is on. It settles as a win one second in.
FIRST_MARKET: Final = "MKT-FIRST"

#: The market that is next in line once the first has settled.
NEXT_MARKET: Final = "MKT-NEXT"

#: The payday the fixture records, in micros.
PAYDAY_MICROS: Final = 100_000_000


@dataclasses.dataclass
class StoryClock:
    """A clock the story moves by hand.

    Attributes:
        now: The current reading, in epoch seconds.
    """

    now: int = FIXED_NOW_EPOCH_S

    def __call__(self) -> int:
        """Return the current reading."""
        return self.now


def story_config(state_dir: Path) -> WindbreakConfig:
    """Return the shipped settings, changed only where a $100 account needs it.

    Args:
        state_dir: Where the off switch's files are looked for.

    Returns:
        A config with no money set aside, one market per tick, and a declared
        bucket for each of the story's markets.
    """
    return WindbreakConfig(
        capital=CapitalConfig(floor_micros=0),
        screener=ScreenerConfig(max_candidates_per_tick=1),
        ops=OpsConfig(state_dir=str(state_dir)),
        correlation=CorrelationConfig(
            tags=tuple(
                CorrelationTagConfig(
                    ticker=ticker,
                    bucket_ids=(bucket,),
                    tagged_at="2025-01-01T00:00:00+00:00",
                )
                for ticker, bucket in (
                    (FIRST_MARKET, "fed-policy"),
                    (NEXT_MARKET, "inflation"),
                )
            )
        ),
    )


def build_story(
    tmp_path: Path,
    clock: StoryClock,
    *,
    books: Path = STORY_BOOKS,
    market_data: MarketDataSource | None = None,
    savings: SavingsConfig | None = None,
    dispatcher: AlertDispatcher | None = None,
) -> PaperTickDeps:
    """Wire the real paper loop onto the story's recordings.

    Args:
        tmp_path: The test's own folder.
        clock: The clock every stage reads.
        books: The recordings to run on.
        market_data: A venue to read the first market live from, or ``None`` to
            replay the recordings.
        savings: The paydays to run, or ``None`` for only the recorded one.
        dispatcher: Where alerts go, or ``None`` for the log.

    Returns:
        The wired tick dependencies, over a fresh ledger.
    """
    report_dir = tmp_path / "reports"
    report_dir.mkdir(exist_ok=True)
    _write_track_records(report_dir)
    deps = build_paper_deps(
        books_dir=books,
        cassette_path=SHIPPED_CASSETTE,
        ledger_path=tmp_path / "ledger.db",
        report_dir=report_dir,
        config=dataclasses.replace(
            story_config(tmp_path / "state"), savings=savings or SavingsConfig()
        ),
        research_tools=_finding_research_tools(tmp_path / "cache"),
        clock=clock,
        dispatcher=dispatcher,
        market_data=market_data,
        live_ticker=None if market_data is None else FIRST_MARKET,
    )
    # The ledger dates its rows by the story's clock too, or a restarted story
    # would find rows from another day.
    deps.store._now = lambda: datetime.fromtimestamp(clock.now, UTC)
    return dataclasses.replace(deps, transport=_NearCertainVoteTransport())
