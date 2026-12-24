"""The owner hears before an AI model or key stops working (issue #693).

Each company is played by recorded answers in the shape its documentation gives.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from windbreak.alerts import AlertType, LoggingLedgerWriter, QuietDispatcher
from windbreak.config import ModelRef, WindbreakConfig
from windbreak.forecast.providers.base import ProviderTimeoutError
from windbreak.forecast.providers.http_cassettes import HttpRequest, HttpResponse
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.scheduler.ai_watch import AiWatch
from windbreak.scheduler.owner_messages import OwnerMessages

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.alerts import AlertSeverity

_HOUR_S = 3_600
_SONNET = "claude-sonnet-5-6"
_SOL = "gpt-6.2-sol"
_TERRA = "gpt-6.1-terra"


class _Phone:
    """A channel that keeps what it was sent."""

    name = "phone"

    def __init__(self) -> None:
        """Start with nothing received."""
        self.received: list[tuple[AlertType, str]] = []

    def send(
        self, alert_type: AlertType, severity: AlertSeverity, message: str
    ) -> None:
        """Keep one message."""
        del severity
        self.received.append((alert_type, message))


class _Company:
    """An AI company that knows a list of models."""

    def __init__(self, *models: dict[str, object]) -> None:
        """Offer some models.

        Args:
            models: Each as the company describes it.
        """
        self.models = {str(model["id"]): model for model in models}
        self.status = 200
        self.down = False
        self.asked: list[str] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        """Answer about one model or all of them."""
        assert request.method == "GET"
        if self.down:
            raise ProviderTimeoutError
        self.asked.append(request.url)
        if self.status != 200:
            return HttpResponse(self.status, "nope")
        name = request.url.partition("/v1/models")[2]
        if not name.startswith("/"):
            return HttpResponse(200, json.dumps({"data": [*self.models.values()]}))
        model = self.models.get(name[1:])
        if model is None:
            return HttpResponse(
                404, json.dumps({"error": {"message": "no such model"}})
            )
        return HttpResponse(200, json.dumps(model))


def _claude(
    name: str, born: str, line: str = "sonnet", **more: object
) -> dict[str, object]:
    """Describe a model as Anthropic does."""
    return {
        "type": "model",
        "id": name,
        "created_at": f"{born}T00:00:00Z",
        "lifecycle": "active",
        "line": line,
        "deprecated_at": None,
        "retires_at": None,
    } | more


def _gpt(name: str, born: int, shutdown: str | None = None) -> dict[str, object]:
    """Describe a model as OpenAI does."""
    return {
        "object": "model",
        "id": name,
        "created": born,
        "owned_by": "openai",
        "shutdown_date": shutdown,
    }


class _World:
    """Two companies, a phone, and a bot that uses three of their models."""

    def __init__(self, store: SqliteLedgerStore) -> None:
        """Start with every model on offer."""
        self.store = store
        self.phone = _Phone()
        self.anthropic = _Company(_claude(_SONNET, "2026-10-01"))
        self.openai = _Company(_gpt(_SOL, 1_790_000_000), _gpt(_TERRA, 1_780_000_000))
        self.now = 1_800_000_000
        self.start()

    def start(self) -> None:
        """Start the program."""
        alerts = QuietDispatcher([self.phone], ledger_writer=LoggingLedgerWriter())
        messages = OwnerMessages(
            self.store, alerts, WindbreakConfig(), component="scheduler"
        )
        self._watch = AiWatch(
            [
                ModelRef("openai", _SOL),
                ModelRef("openai", _TERRA),
                ModelRef("anthropic", _SONNET),
            ],
            {"openai": self.openai, "anthropic": self.anthropic},
            key_names={"openai": "MY_OPENAI_KEY", "anthropic": "MY_CLAUDE_KEY"},
            dispatcher=alerts,
            send_once=messages.send_once,
        )

    def is_paused(self) -> bool:
        """Run an hour's beat."""
        self.now += _HOUR_S
        return self._watch.is_paused(self.now)

    def is_paused_a_minute_later(self) -> bool:
        """Run a beat soon after the last."""
        self.now += 60
        return self._watch.is_paused(self.now)


@pytest.fixture(name="world")
def _world(tmp_path: Path) -> Iterator[_World]:
    """Everything in working order."""
    store = SqliteLedgerStore(tmp_path / "ledger.db")
    yield _World(store)
    store.close()


def test_nothing_is_said_while_everything_works(world: _World) -> None:
    """And each model is asked about once an hour, not on every beat."""
    assert not world.is_paused()
    assert not world.is_paused_a_minute_later()

    assert world.phone.received == []
    assert world.openai.asked == [
        f"https://api.openai.com/v1/models/{_SOL}",
        f"https://api.openai.com/v1/models/{_TERRA}",
    ]
    assert world.anthropic.asked == [f"https://api.anthropic.com/v1/models/{_SONNET}"]


def test_a_model_with_a_retirement_date_is_a_warning_ahead_of_time(
    world: _World,
) -> None:
    """Once, across restarts, with a replacement proposed and forecasts going on."""
    world.openai.models[_SOL]["shutdown_date"] = "2027-03-01"
    for name, born, shutdown in (
        ("gpt-6.3-sol", 1_795_000_000, None),
        ("gpt-6.4-sol", 1_796_000_000, None),
        ("gpt-6.5-sol", 1_797_000_000, "2027-04-01"),
        ("gpt-6.5-sol-audio", 1_797_000_000, None),
        ("gpt-7-luna", 1_798_000_000, None),
    ):
        world.openai.models[name] = _gpt(name, born, shutdown)

    for _ in range(3):
        assert not world.is_paused()
        world.start()

    [(kind, words)] = world.phone.received
    assert kind is AlertType.AI_MODEL_ENDING
    assert words.startswith(
        f"OpenAI retires the AI model {_SOL} on March 1, 2027. Forecasts pause then. "
        "Its newest model of the same kind is gpt-6.4-sol.\n\nWhat to do: Pick another"
    )


def test_a_date_that_moves_is_said_again(world: _World) -> None:
    """The owner planned around the old one."""
    for day in ("2027-03-01", "2027-06-01"):
        world.openai.models[_SOL]["shutdown_date"] = day
        world.is_paused()

    assert len(world.phone.received) == 2


@pytest.mark.parametrize("still_listed", [True, False])
def test_a_retired_model_pauses_forecasts_and_a_replacement_is_proposed(
    world: _World, still_listed: bool
) -> None:
    """The company says which line a model belongs to, and it's never switched."""
    world.anthropic.models = {
        str(model["id"]): model
        for model in (
            _claude("claude-sonnet-6", "2027-01-05"),
            _claude("claude-sonnet-5-7", "2026-12-01"),
            _claude("claude-opus-6", "2027-01-09", "opus"),
            _claude("claude-sonnet-7", "2027-01-10", lifecycle="deprecated"),
        )
    }
    if still_listed:
        world.anthropic.models[_SONNET] = _claude(
            _SONNET, "2026-10-01", lifecycle="retired"
        )

    assert world.is_paused()
    assert world.is_paused_a_minute_later()
    assert world.is_paused()

    [(kind, words)] = world.phone.received
    assert kind is AlertType.AI_MODEL_RETIRED
    assert f"Anthropic has retired the AI model {_SONNET}, so no forecasts" in words
    assert ("Its newest model of the same kind is claude-sonnet-6." in words) == (
        still_listed
    )
    assert "What to do: Pick another model" in words


def test_a_refused_key_pauses_forecasts_until_it_works(world: _World) -> None:
    """One message names the key's variable, and a later refusal is news again."""
    world.openai.status = 401
    assert world.is_paused()
    assert world.is_paused()
    [(kind, words)] = world.phone.received
    assert kind is AlertType.KEY_REFUSED
    assert "OpenAI refused the key in MY_OPENAI_KEY" in words

    world.openai.status = 200
    assert not world.is_paused()
    world.openai.status = 401
    assert world.is_paused()
    assert [kind for kind, _ in world.phone.received] == [AlertType.KEY_REFUSED] * 2


@pytest.mark.parametrize("status", [403, 429, 500])
def test_an_answer_that_says_nothing_about_the_model_changes_nothing(
    world: _World, status: int
) -> None:
    """A key that may not list models can still be good for asking them."""
    world.openai.status = status
    assert not world.is_paused()
    assert world.phone.received == []


def test_an_outage_changes_nothing(world: _World) -> None:
    """Neither good news nor bad, and one failed try per company is enough."""
    world.openai.down = world.anthropic.down = True
    assert not world.is_paused()

    world.openai.down = world.anthropic.down = False
    del world.openai.models[_SOL]
    assert world.is_paused()
    world.openai.down = True
    assert world.is_paused()

    assert [kind for kind, _ in world.phone.received] == [AlertType.AI_MODEL_RETIRED]


def test_a_name_that_isn_t_one_is_never_passed_on(world: _World) -> None:
    """What a company answers ends up in the owner's messages."""
    del world.openai.models[_SOL]
    strange = "gpt-sol-visit example.com now"
    world.openai.models[strange] = _gpt(strange, 1_799_000_000)

    assert world.is_paused()

    [(_, words)] = world.phone.received
    assert "example" not in words
    assert "same kind" not in words


def test_an_answer_that_makes_no_sense_is_no_retirement(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text, a list, or a date nobody can read."""
    for body in ("<html>", "[]", '{"shutdown_date": "soon"}'):
        monkeypatch.setattr(
            world.openai, "send", lambda _request, body=body: HttpResponse(200, body)
        )
        assert not world.is_paused()

    assert world.phone.received == []
