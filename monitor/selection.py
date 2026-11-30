"""Choose the numbers each game fixes: ML-weighted 반자동, or plain 자동 when that is not possible.

`genType "2"` is 동행복권's 반자동 game: the numbers we send stay, the rest are drawn for us.
The format was cross-checked against a library that sends 반자동 for real (`roeniss/dhlottery-api`,
PyPI `dhapi`): `genType` `"2"` with `arrGameChoiceNum` as plain comma-separated integers, no
zero padding — `"3,7,11"`, not `"03,07,11"`. The same field with `genType "1"` (수동) is what
the other public bots send, and it uses the same comma-separated shape.

Anything that goes wrong while loading history or training — a blocked API, a short or broken
history file, a bug in the model — becomes `자동` (`genType "0"`) for that run, so a purchase
still happens. The fallback is reported by code only, never by numbers or balance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import random
import re

from . import ml
from .draws import history as load_history

SEMI, AUTO = "semi", "auto"
SLOTS = "ABCDE"


@dataclass(frozen=True)
class Selection:
    """Per-game fixed numbers; an empty tuple means the game is fully automatic."""

    mode: str
    semi_count: int
    tickets: tuple[tuple[int, ...], ...] = field(default=())
    detail: dict = field(default_factory=dict)

    def numbers(self, index: int) -> tuple[int, ...]:
        return self.tickets[index] if 0 <= index < len(self.tickets) else ()


def format_numbers(numbers: tuple[int, ...]) -> str:
    """Numbers zero-padded and space-separated, the same shape `records/purchases.csv` uses."""
    return " ".join(f"{n:02d}" for n in numbers)


def failure_code(error: Exception) -> str:
    """A short diagnostic token for a fallback, never the exception text itself."""
    if isinstance(error, ml.HistoryError):
        text = str(error)
        return text if re.fullmatch(r"[a-z_]{1,30}", text) else "history_invalid"
    if isinstance(error, ValueError):
        return "selection_invalid"
    return "selection_unavailable"


def choose(round_no: int, games: int, semi_count: int = ml.DEFAULT_SEMI_COUNT, *, loader=None,
           rng=None) -> Selection:
    """Pick 반자동 numbers for `round_no`, or fall back to 자동 without raising."""
    if semi_count == 0:
        return Selection(AUTO, 0, detail={"selection_mode": AUTO, "selection_code": "auto_requested"})
    if not 1 <= semi_count <= 5:
        raise ValueError("invalid_semi_count")
    if not 1 <= games <= len(SLOTS):
        raise ValueError("invalid_game_count")
    try:
        draws, info = (loader or load_history)(round_no - 1)
        model = ml.train(draws)
        ranked = ml.score(draws, model)
        rng = rng or random.SystemRandom()
        tickets = tuple(ml.pick_weighted(ranked, semi_count, rng) for _ in range(games))
    except Exception as error:  # noqa: BLE001 — any failure here must not stop a purchase.
        return Selection(AUTO, 0, detail={"selection_mode": AUTO, "selection_code": "ml_fallback",
                                          "ml_error": failure_code(error)})
    return Selection(SEMI, semi_count, tickets,
                     {"selection_mode": SEMI, "selection_code": "ml_ready", "semi_count": semi_count,
                      **info, **model.detail()})


def game_params(games: int, selection: Selection | None) -> list[dict]:
    """The `param` array `execBuy.do` expects, one entry per game slot."""
    params = []
    for index, slot in enumerate(SLOTS[:games]):
        numbers = selection.numbers(index) if selection else ()
        if numbers:
            params.append({"genType": "2", "arrGameChoiceNum": ",".join(str(n) for n in numbers), "alpabet": slot})
        else:
            params.append({"genType": "0", "arrGameChoiceNum": None, "alpabet": slot})
    return params


__all__ = ["AUTO", "SEMI", "Selection", "choose", "failure_code", "format_numbers", "game_params"]
