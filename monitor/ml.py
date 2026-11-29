"""Lotto number scoring: a Python port of `lotto-lab`'s pooled logistic regression.

The reference model (`openhuman-apps`, branch `codex/lotto-lab`, `lotto-lab/dist/engine.js`,
method `ml`) turns past draws into one probability per number with five features:

    최근 20회 빈도 · 최근 100회 빈도 · 최근 300회 빈도 · 미출현 간격 · 직전 회차 출현

Each feature is standardized the same way the reference does it (frequency against the fair
6/45 rate, gap against 6.5 draws, previous-draw flag against the same rate). Training is a
full-batch gradient descent over one row per (number, draw) pair, for 70 epochs at learning
rate 0.12 with L2 0.025, starting from the base-rate intercept. Numbers are then scored as
`sigmoid(intercept + weights · feature)` for the round about to be drawn.

The score is a model estimate, not a verified winning probability. The features carry almost
no signal — measured weights are ~0.002 against a base rate of 6/45 — so the ranking is a
light tilt, not a prediction. It is used only as a sampling weight.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random

BASE_RATE = 6 / 45
WINDOWS = (20, 100, 300)
GAP_CAP = 45
PARTS = 45
TRAIN_FIRST_TARGET = 50  # rows exist once 50 rounds of history precede the target draw
MIN_HISTORY = 60  # the reference refuses to train on fewer than 60 rounds
EPOCHS = 70
LEARNING_RATE = 0.12
L2 = 0.025
MIN_WEIGHT = 0.000001
DEFAULT_SEMI_COUNT = 3


class HistoryError(ValueError):
    """History that cannot be trusted for training. The caller falls back to 자동."""


@dataclass(frozen=True)
class Draw:
    round: int
    date: str
    numbers: tuple[int, ...]
    bonus: int


@dataclass(frozen=True)
class Model:
    weights: tuple[float, ...]
    intercept: float
    training_start_round: int
    training_end_round: int
    training_rows: int

    def detail(self) -> dict:
        return {"ml_training_start": self.training_start_round, "ml_training_end": self.training_end_round,
                "ml_training_rows": self.training_rows, "ml_epochs": EPOCHS}


def normalize(draws) -> tuple[Draw, ...]:
    """Validate and sort past draws: contiguous rounds, rising dates, six unique numbers."""
    rows = []
    for item in draws:
        if isinstance(item, Draw):
            rows.append(item)
            continue
        try:
            rows.append(Draw(int(item["round"]), str(item["date"]), tuple(int(n) for n in item["numbers"]),
                             int(item["bonus"])))
        except (KeyError, TypeError, ValueError):
            raise HistoryError("history_row") from None
    rows.sort(key=lambda d: d.round)
    previous = None
    for draw in rows:
        if previous is not None:
            if draw.round != previous.round + 1:
                raise HistoryError("history_gap")
            if draw.date <= previous.date:
                raise HistoryError("history_order")
        if len(draw.numbers) != 6 or len(set(draw.numbers)) != 6:
            raise HistoryError("history_numbers")
        if not all(1 <= n <= PARTS for n in draw.numbers + (draw.bonus,)):
            raise HistoryError("history_numbers")
        if draw.bonus in draw.numbers:
            raise HistoryError("history_numbers")
        if not len(draw.date) == 10 or draw.date[4] != "-" or draw.date[7] != "-" or not draw.date.replace("-", "").isdigit():
            raise HistoryError("history_date")
        previous = draw
    return tuple(rows)


class History:
    """Cumulative count and last-seen index per number, as the reference builds them."""

    def __init__(self, draws: tuple[Draw, ...]):
        self.draws = draws
        self.counts: list[list[int]] = [[0] * (PARTS + 1)]
        self.last_seen: list[list[int]] = [[-1] * (PARTS + 1)]
        counts, seen = self.counts[0], self.last_seen[0]
        for index, draw in enumerate(draws):
            counts = counts.copy()
            seen = seen.copy()
            for number in draw.numbers:
                counts[number] += 1
                seen[number] = index
            self.counts.append(counts)
            self.last_seen.append(seen)

    def count(self, end: int, number: int, window: int) -> int:
        start = max(0, end - window)
        return self.counts[end][number] - self.counts[start][number]

    def gap(self, end: int, number: int) -> int:
        seen = self.last_seen[end][number]
        return end if seen < 0 else end - 1 - seen

    def previous_hit(self, end: int, number: int) -> int:
        return 1 if self.last_seen[end][number] == end - 1 else 0


def _sigmoid(value: float) -> float:
    return 1 / (1 + math.exp(-max(-35.0, min(35.0, value))))


def features(history: History, end: int, number: int) -> list[float]:
    """The reference `featureAt`: three window frequencies, capped gap, previous-draw flag."""
    row = []
    for window in WINDOWS:
        size = min(window, end)
        rate = history.count(end, number, window) / size
        row.append((rate - BASE_RATE) / math.sqrt(BASE_RATE * (1 - BASE_RATE) / size))
    row.append((min(history.gap(end, number), GAP_CAP) - 6.5) / 7.5)
    row.append((history.previous_hit(end, number) - BASE_RATE) / math.sqrt(BASE_RATE * (1 - BASE_RATE)))
    return row


def train(draws, training_end: int | None = None) -> Model:
    """Full-batch logistic regression over rows [50, training_end) × numbers 1..45.

    Row `end` learns from draws before it and is labelled by draw `end`, so no target round
    ever sees its own numbers. The five-feature gradient is unrolled by hand: the watchdog
    runs this on every purchase, and a plain generator loop costs several extra seconds.
    """
    rows = normalize(draws)
    end = len(rows) if training_end is None else int(training_end)
    if end < MIN_HISTORY or end > len(rows):
        raise HistoryError("history_short")
    key = (rows[0].round, rows[end - 1].round, end)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    history = History(rows)
    start = TRAIN_FIRST_TARGET
    size = (end - start) * PARTS
    if size <= 0:
        raise HistoryError("history_short")
    flat: list[float] = []
    labels: list[int] = []
    for target in range(start, end):
        winners = set(rows[target].numbers)
        for number in range(1, PARTS + 1):
            flat.extend(features(history, target, number))
            labels.append(1 if number in winners else 0)
    w0 = w1 = w2 = w3 = w4 = 0.0
    intercept = math.log(BASE_RATE / (1 - BASE_RATE))
    for _ in range(EPOCHS):
        intercept_gradient = 0.0
        g0 = g1 = g2 = g3 = g4 = 0.0
        index = 0
        for label in labels:
            x0, x1, x2, x3, x4 = flat[index], flat[index + 1], flat[index + 2], flat[index + 3], flat[index + 4]
            index += 5
            z = intercept + w0 * x0 + w1 * x1 + w2 * x2 + w3 * x3 + w4 * x4
            error = _sigmoid(z) - label
            intercept_gradient += error
            g0 += error * x0
            g1 += error * x1
            g2 += error * x2
            g3 += error * x3
            g4 += error * x4
        intercept -= LEARNING_RATE * intercept_gradient / size
        w0 -= LEARNING_RATE * (g0 / size + L2 * w0)
        w1 -= LEARNING_RATE * (g1 / size + L2 * w1)
        w2 -= LEARNING_RATE * (g2 / size + L2 * w2)
        w3 -= LEARNING_RATE * (g3 / size + L2 * w3)
        w4 -= LEARNING_RATE * (g4 / size + L2 * w4)
    model = Model((w0, w1, w2, w3, w4), intercept, rows[start].round, rows[end - 1].round, size)
    if len(_CACHE) >= 4:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = model
    return model


_CACHE: dict = {}


def score(draws, model: Model | None = None) -> list[tuple[int, float]]:
    """`(number, score)` for the next round, descending by score then ascending by number."""
    rows = normalize(draws)
    model = model or train(rows)
    history = History(rows)
    end = len(rows)
    ranked = []
    for number in range(1, PARTS + 1):
        row = features(history, end, number)
        z = model.intercept + sum(w * v for w, v in zip(model.weights, row))
        ranked.append((number, _sigmoid(z)))
    ranked.sort(key=lambda item: (-item[1], item[0]))
    return ranked


def pick_weighted(ranked: list[tuple[int, float]], count: int, rng) -> tuple[int, ...]:
    """Weighted random draw without replacement, as the reference's `pickWeighted`.

    Every score is floored at 1e-6 so a zero or negative score can never make a number
    unreachable or break the running total.
    """
    if not 1 <= count <= PARTS:
        raise ValueError("invalid_semi_count")
    pool = [[number, max(MIN_WEIGHT, value)] for number, value in ranked]
    chosen = []
    for _ in range(count):
        total = sum(weight for _, weight in pool)
        target = rng.random() * total
        index = len(pool) - 1
        for position, (_, weight) in enumerate(pool):
            target -= weight
            if target < 0:
                index = position
                break
        chosen.append(pool.pop(index)[0])
    return tuple(sorted(chosen))


def pick_tickets(draws, games: int, count: int = DEFAULT_SEMI_COUNT, rng=None) -> tuple[tuple[int, ...], ...]:
    """One independent weighted draw of `count` numbers per game.

    Game 2 does not depend on game 1's numbers, so buying several games in one request, or
    one game a day, gives a different combination each time.
    """
    if not 1 <= games <= 5:
        raise ValueError("invalid_game_count")
    rng = rng or random.SystemRandom()
    ranked = score(draws)
    return tuple(pick_weighted(ranked, count, rng) for _ in range(games))
