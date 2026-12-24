"""Hear from the AI companies when a model or a key is about to stop (issue #693).

Once an hour the bot asks each company about the models it uses. Asking is free. A
company that has set a date for retiring a model says so there, and the owner is
told as soon as it does. Once a model is gone, or a key is refused, no forecasts are
made until that's put right. The bot proposes a replacement and never picks one.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Final, Protocol
from urllib.parse import quote

from windbreak.alerts import AlertType
from windbreak.forecast.providers.base import ProviderVoteError
from windbreak.forecast.providers.http_cassettes import HttpRequest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from windbreak.alerts import AlertDispatcher
    from windbreak.config import ModelRef
    from windbreak.forecast.providers.http_cassettes import HttpTransport

_LOGGER = logging.getLogger(__name__)

#: How long an answer is trusted before asking again.
_ASK_EVERY_S: Final = 3_600

_OK: Final = 200
_KEY_REFUSED: Final = 401
_NO_SUCH_MODEL: Final = 404

#: What a model's name may look like, before a company's word for it is passed on.
_MODEL_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")

#: One model as a company describes it.
_Entry = dict[str, object]


class SendOnce(Protocol):
    """Sends the owner a message, unless the same one was sent before."""

    def __call__(
        self,
        kind: str,
        about: str,
        alert_type: AlertType,
        words: str,
        now_epoch_s: int,
        /,
    ) -> None:
        """Send one message."""
        ...


@dataclass(frozen=True, slots=True)
class _Company:
    """How one AI company describes its models.

    Attributes:
        name: What the owner calls it.
        models_url: Where one model is asked about, by name.
        list_url: Where every model is listed.
        last_day_field: The field holding the day a model is retired.
        born_field: The field that orders models by age.
        kind_of: Says what kind of model an entry is, or ``None`` if it can't be told.
    """

    name: str
    models_url: str
    list_url: str
    last_day_field: str
    born_field: str
    kind_of: Callable[[_Entry], object]


def _kind_from_name(entry: _Entry) -> object:
    """Return the words in a model's name, which its successors share."""
    words = [part for part in str(entry.get("id")).split("-") if part.isalpha()]
    return tuple(words) or None


def _kind_from_line(entry: _Entry) -> object:
    """Return the line the company says a model belongs to."""
    return entry.get("line")


_ANTHROPIC_MODELS: Final = "https://api.anthropic.com/v1/models"
_OPENAI_MODELS: Final = "https://api.openai.com/v1/models"

_COMPANIES: Final[Mapping[str, _Company]] = {
    "anthropic": _Company(
        "Anthropic",
        _ANTHROPIC_MODELS,
        # Retired models are listed only when asked for, and one of them can be the
        # model whose kind is wanted.
        f"{_ANTHROPIC_MODELS}?limit=1000&lifecycle%5B%5D=active"
        "&lifecycle%5B%5D=deprecated&lifecycle%5B%5D=retired",
        "retires_at",
        "created_at",
        _kind_from_line,
    ),
    "openai": _Company(
        "OpenAI",
        _OPENAI_MODELS,
        _OPENAI_MODELS,
        "shutdown_date",
        "created",
        _kind_from_name,
    ),
}


@dataclass(frozen=True, slots=True)
class _Answer:
    """What a company said to one question."""

    status: int
    body: _Entry


def _ask(http: HttpTransport, url: str) -> _Answer | None:
    """Ask a company one question.

    Returns:
        Its answer, or ``None`` if it couldn't be reached. An answer that isn't an
        object reads as an empty one.
    """
    try:
        response = http.send(HttpRequest(method="GET", url=url, body=""))
    except ProviderVoteError:
        return None
    try:
        body = json.loads(response.body, parse_float=str)
    except ValueError:
        body = None
    return _Answer(response.status_code, body if isinstance(body, dict) else {})


def _day(value: object) -> date | None:
    """Read the day out of a date or a time, if there is one."""
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _entries(listed: object) -> list[_Entry]:
    """Return the models in a company's list, leaving out what isn't one."""
    if not isinstance(listed, list):
        return []
    return [
        entry
        for entry in listed
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]


def _same_kind(company: _Company, name: str, entries: list[_Entry]) -> list[_Entry]:
    """Return the models that are of the same kind as a named one.

    A model the company no longer lists goes by its name alone.
    """
    by_name: _Entry = {"id": name}
    kind = company.kind_of(next((e for e in entries if e["id"] == name), by_name))
    if kind is None:
        return []
    return [entry for entry in entries if company.kind_of(entry) == kind]


def _is_offered(entry: _Entry, company: _Company) -> bool:
    """Say whether a company still offers a model, with no end in sight."""
    return (
        entry.get("lifecycle", "active") == "active"
        and _day(entry.get(company.last_day_field)) is None
        and _MODEL_NAME.fullmatch(str(entry.get("id"))) is not None
    )


class AiWatch:
    """Watches the AI models and keys the forecasts depend on."""

    def __init__(
        self,
        models: Iterable[ModelRef],
        https: Mapping[str, HttpTransport],
        *,
        key_names: Mapping[str, str],
        dispatcher: AlertDispatcher,
        send_once: SendOnce,
    ) -> None:
        """Start with nothing known to be wrong.

        Args:
            models: Every model the forecasts use.
            https: How each company is reached, by provider name.
            key_names: The environment variable each company's key is in.
            dispatcher: Tells the owner about something that has stopped.
            send_once: Tells the owner about something that is going to.
        """
        self._models = tuple(
            model for model in dict.fromkeys(models) if model.provider in _COMPANIES
        )
        self._https = https
        self._key_names = key_names
        self._dispatcher = dispatcher
        self._send_once = send_once
        self._ask_again_at: int | None = None
        self._trouble: set[str] = set()
        self._told: set[str] = set()

    def is_paused(self, now_epoch_s: int) -> bool:
        """Ask about every model if it's time, and say whether to make no forecasts.

        Args:
            now_epoch_s: The current time.
        """
        if self._ask_again_at is None or now_epoch_s >= self._ask_again_at:
            self._ask_again_at = now_epoch_s + _ASK_EVERY_S
            for provider in dict.fromkeys(model.provider for model in self._models):
                self._ask_company(provider, now_epoch_s)
        return bool(self._trouble)

    def _ask_company(self, provider: str, now_epoch_s: int) -> None:
        """Ask one company about its models, until it can't be reached."""
        company = _COMPANIES[provider]
        for model in self._models:
            if model.provider != provider:
                continue
            url = f"{company.models_url}/{quote(model.model, safe='')}"
            answer = _ask(self._https[provider], url)
            if answer is None:
                # An outage says nothing about the model, so what was known stands.
                return
            if answer.status == _KEY_REFUSED:
                self._key_refused(provider)
                return
            self._heard(model, answer, now_epoch_s)

    def _key_refused(self, provider: str) -> None:
        """Pause, and tell the owner whose key it was."""
        self._stopped(
            provider,
            AlertType.KEY_REFUSED,
            f"{_COMPANIES[provider].name} refused the key in "
            f"{self._key_names[provider]}, so no forecasts are made and no new bets "
            "are placed.",
        )

    def _heard(self, model: ModelRef, answer: _Answer, now_epoch_s: int) -> None:
        """Act on what a company said about one model."""
        if answer.status not in {_OK, _NO_SUCH_MODEL}:
            _LOGGER.warning("no word on %s: status %d", model.model, answer.status)
            return
        self._working_again(model.provider, AlertType.KEY_REFUSED)
        company = _COMPANIES[model.provider]
        if answer.status == _NO_SUCH_MODEL or answer.body.get("lifecycle") == "retired":
            self._stopped(
                model.model,
                AlertType.AI_MODEL_RETIRED,
                f"{company.name} has retired the AI model {model.model}, so no "
                "forecasts are made and no new bets are placed."
                f"{self._proposal(model)}",
            )
            return
        self._working_again(model.model, AlertType.AI_MODEL_RETIRED)
        last_day = _day(answer.body.get(company.last_day_field))
        if last_day is not None:
            self._send_once(
                "model",
                f"{model.model} {last_day.isoformat()}",
                AlertType.AI_MODEL_ENDING,
                f"{company.name} retires the AI model {model.model} on "
                f"{last_day:%B} {last_day.day}, {last_day.year}. Forecasts pause "
                f"then.{self._proposal(model)}",
                now_epoch_s,
            )

    def _stopped(self, what: str, alert_type: AlertType, words: str) -> None:
        """Note that something has stopped, and tell the owner once."""
        self._trouble.add(what)
        if what in self._told:
            return
        if not self._dispatcher.dispatch(alert_type, words).was_dropped:
            self._told.add(what)

    def _working_again(self, what: str, alert_type: AlertType) -> None:
        """Note that something works, so the next time it stops is news."""
        if what in self._trouble:
            self._trouble.remove(what)
            self._told.discard(what)
            self._dispatcher.put_right(alert_type)

    def _proposal(self, model: ModelRef) -> str:
        """Name the company's newest model of the same kind, if there is one."""
        company = _COMPANIES[model.provider]
        answer = _ask(self._https[model.provider], company.list_url)
        entries = [] if answer is None else _entries(answer.body.get("data"))
        in_use = {used.model for used in self._models}
        offered = [
            entry
            for entry in _same_kind(company, model.model, entries)
            if entry.get("id") not in in_use and _is_offered(entry, company)
        ]
        if not offered:
            return ""
        newest = max(offered, key=lambda entry: str(entry.get(company.born_field)))
        return f" Its newest model of the same kind is {newest['id']}."
