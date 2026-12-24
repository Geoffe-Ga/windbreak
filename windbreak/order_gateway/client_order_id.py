"""Deterministic client-order-id derivation for the Order Gateway (issue #38).

The Gateway needs a stable, content-addressed identity for every intent it
submits so that a resubmission of the *same* economic order -- even under a
fresh approval token -- is recognizably the same order, and so a crash-recovery
join (issue #40) can re-associate a persisted transition with the intent that
produced it. :func:`client_order_id` supplies that identity: a pure,
deterministic SHA-256 digest over the intent's field values, hashed through the
ledger's :func:`~windbreak.ledger.events.canonical_json` so the encoding is
byte-stable regardless of mapping insertion order.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from windbreak.ledger.events import canonical_json

if TYPE_CHECKING:
    from windbreak.riskkernel.checks import OrderIntent


def intent_fields(intent: OrderIntent) -> dict[str, object]:
    """Return an intent's nine fields, as they are hashed and journalled.

    One projection for both, because a restart works out an order's id again
    from the journal: the nine fields are the recovery contract, so adding,
    dropping or renaming one breaks it for every order already journalled.

    Args:
        intent: The order intent.

    Returns:
        The fields by name, with every scaled-integer one as its bare ``.value``
        int, never a float (SPEC S6.1).
    """
    return {
        "intent_id": intent.intent_id,
        "market_ticker": intent.market_ticker,
        "outcome": intent.outcome,
        "action": intent.action,
        "price": intent.price.value,
        "size": intent.size.value,
        "max_notional": intent.max_notional.value,
        "implied_probability": intent.implied_probability.value,
        "idempotency_key": intent.idempotency_key,
    }


def client_order_id(intent: OrderIntent) -> str:
    """Derive the deterministic client-order-id for ``intent``.

    Returns the lowercase-hex SHA-256 digest (64 characters) of the canonical
    JSON encoding of :func:`intent_fields`. The function is pure and
    deterministic -- it reads no clock and draws no randomness -- so two
    independently constructed but field-equal intents always hash identically,
    and any single differing field yields a different digest.

    Args:
        intent: The order intent to derive an id for.

    Returns:
        The 64-character, lowercase-hex SHA-256 client-order-id.
    """
    return hashlib.sha256(
        canonical_json(intent_fields(intent)).encode("utf-8")
    ).hexdigest()
