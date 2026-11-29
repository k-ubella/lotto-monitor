"""Past draw history for the model: a bundled baseline plus the rounds the public API adds.

`monitor/data/draws.json` carries every draw from 1회 (2002-12-07) through the 1246회 of the
`lotto-lab` reference plus the rounds drawn since, so a run only has to ask the public
동행복권 API for rounds newer than the file. The API call needs no login, so nothing about the
account or the deposit travels with it.

Loading never raises for a missing round: a failed lookup just leaves the history one round
shorter, and the caller decides whether what remains is enough to train on.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import time
from urllib.parse import quote
import urllib.request

from .ml import Draw, HistoryError, normalize

DATA_PATH = Path(__file__).with_name("data") / "draws.json"
DRAW_API = "https://www.dhlottery.co.kr/lt645/selectPstLt645Info.do?srchLtEpsd={}"
DRAW_REFERER = "https://www.dhlottery.co.kr/lt645/result"
MAX_BACKFILL = 120  # 한 실행에서 새로 받아 볼 회차 수 상한
BACKFILL_BUDGET = 20.0  # 백필에 쓰는 시간 상한(초). 구매 워크플로 제한 안에 남긴다.
FETCH_TIMEOUT = 8.0


def load_bundled(path=None) -> tuple[Draw, ...]:
    path = Path(path or DATA_PATH)
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HistoryError("history_file") from None
    if not isinstance(rows, list) or not rows:
        raise HistoryError("history_file")
    return normalize(rows)


def parse_draw(payload: object, round_no: int) -> Draw:
    """Read one round from `selectPstLt645Info.do`; raise ValueError on any other shape."""
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("draw_missing")
    row = next((r for r in rows if isinstance(r, dict) and str(r.get("ltEpsd")) == str(round_no)), None)
    if row is None:
        raise ValueError("draw_missing")
    try:
        numbers = tuple(sorted(int(row[f"tm{i}WnNo"]) for i in range(1, 7)))
        bonus = int(row["bnsWnNo"])
        ymd = str(row["ltRflYmd"])
        date = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        datetime.strptime(date, "%Y-%m-%d")
    except (KeyError, TypeError, ValueError):
        raise ValueError("draw_shape") from None
    if len(set(numbers + (bonus,))) != 7 or not all(1 <= n <= 45 for n in numbers + (bonus,)):
        raise ValueError("draw_shape")
    return Draw(round_no, date, numbers, bonus)


def fetch_draw(round_no: int) -> Draw:
    """One unauthenticated public-API lookup. Plain `urllib` so tests need no dependency."""
    request = urllib.request.Request(
        DRAW_API.format(quote(str(round_no))),
        headers={"User-Agent": "Mozilla/5.0", "Referer": DRAW_REFERER, "X-Requested-With": "XMLHttpRequest"},
    )
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
        body = response.read()
    if body.lstrip()[:1] == b"<":
        raise ValueError("html_instead_of_json")
    return parse_draw(json.loads(body.decode("utf-8")), round_no)


def history(target_round: int, *, path=None, fetch=fetch_draw, max_backfill: int = MAX_BACKFILL,
            budget: float = BACKFILL_BUDGET, clock=time.monotonic) -> tuple[tuple[Draw, ...], dict]:
    """Draws up to `target_round`, newest gaps filled from the public API.

    `target_round` is the round about to be drawn, so its own numbers can never be included.
    Returns the contiguous history that was available together with safe diagnostic values.
    """
    if target_round < 1:
        raise HistoryError("history_target")
    rows = load_bundled(path)
    kept = tuple(draw for draw in rows if draw.round <= target_round)
    if not kept:
        raise HistoryError("history_target")
    detail = {"ml_expected_round": target_round, "ml_backfill": 0, "ml_source": "bundled"}
    if kept[-1].round == target_round:
        return kept, {**detail, "ml_rounds": len(kept), "ml_last_round": kept[-1].round}
    started = clock()
    fetched: list[Draw] = []
    for round_no in range(kept[-1].round + 1, target_round + 1):
        if len(fetched) >= max_backfill or clock() - started > budget:
            break
        try:
            draw = fetch(round_no)
        except Exception:
            break  # 남은 회차는 다음 실행에서 받는다. 학습은 지금 있는 데까지로 한다.
        if draw.round != round_no:
            break
        fetched.append(draw)
    combined = kept + tuple(fetched)
    detail["ml_backfill"] = len(fetched)
    detail["ml_source"] = "bundled+api" if fetched and combined[-1].round == target_round else (
        "bundled+api_partial" if fetched else "bundled_only")
    try:
        combined = normalize(combined)
    except HistoryError:
        # 받아 온 회차가 파일과 이어지지 않으면 파일만 쓴다.
        combined, detail["ml_backfill"] = kept, 0
        detail["ml_source"] = "bundled_only"
    detail["ml_rounds"] = len(combined)
    detail["ml_last_round"] = combined[-1].round
    return combined, detail


__all__ = ["DATA_PATH", "Draw", "fetch_draw", "history", "load_bundled", "parse_draw"]
