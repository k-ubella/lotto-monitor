"""ML 실험 일지: 돈이 들지 않는 가상 예측(Top 10 / Top 20)과 실제 반자동 구매의 회차별 적중 기록.

매 회차마다 두 가지를 남긴다.

- 가상 예측: ML 점수 상위 10개(`top10`)와 상위 20개(`top20`). 사지 않는 번호이므로 표본을
  빨리 쌓는 용도다. 추첨 뒤 본번호 6개와 몇 개가 겹쳤는지(`top10_hits`, `top20_hits`)를 적는다.
  보너스 번호는 적중으로 세지 않는다.
- 실제 구매: 그 회차에 산 게임마다 `ml_numbers`(ML이 고정한 번호)와 자동으로 채워진 나머지
  번호를 나눠 각각 몇 개 맞았는지 적는다.

**누수 없음**: 어떤 회차의 예측이든 그 회차 *직전까지*의 당첨번호로만 학습한다
(`training_end = round - 1`). 그래서 백테스트로 과거 회차를 채워도 실제 구매 때의 예측과
같은 조건이고, 추첨 결과를 미리 본 값이 섞이지 않는다. `ml.train(draws, training_end)`의
마지막 학습 행은 `round - 1`을 정답으로 쓰므로 목표 회차의 번호는 학습에 들어가지 않는다.

파일은 `records/ml_experiment.json` 하나다(`lotto-lab` 웹페이지가 이 파일을 그대로 읽는다).
회차별 항목은 한 번 정해지면 바뀌지 않는다: 예측은 추첨 전에, 적중 수는 추첨 뒤에 한 번만 쓴다.

갱신 경로(워크플로를 새로 만들지 않아도 되도록 기존 명령에 붙였다):

- `python3 -m monitor stats` (구매·당첨 기록 커밋 job이 이미 실행): 진행 중인 회차의 예측을
  기록하고, 이미 추첨된 회차의 적중 수를 채운다.
- `python3 -m monitor check --save`: 방금 확인한 당첨번호로 같은 갱신을 한 번 더 한다.
- `python3 -m monitor ml-experiment --backfill 30`: 최근 30회차를 한꺼번에 채우는 1회성 명령.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path

from . import ml
from .balance import KST
from .draws import history as load_history
from .purchase import record_path

TOP10, TOP20 = 10, 20
PARTS = 45
DRAWN = 6
RANDOM_TOP10 = TOP10 * DRAWN / PARTS  # 10개를 무작위로 찍었을 때 기대 적중 1.33개
RANDOM_TOP20 = TOP20 * DRAWN / PARTS  # 20개를 무작위로 찍었을 때 기대 적중 2.67개
RANDOM_PER_NUMBER = DRAWN / PARTS  # 번호 하나가 당첨번호에 들어갈 확률 13.33%
FILE_NAME = "ml_experiment.json"
SCHEMA = 1
DEFAULT_BACKFILL = 30

TOTAL_KEYS = ("games", "semi_games", "unknown_picks", "auto_only_games", "ml_picks", "ml_hits", "auto_picks", "auto_hits")


def empty_document() -> dict:
    return {"schema": SCHEMA, "updated_at": None, "method": method_note(),
            "random_expectation": {"top10": round(RANDOM_TOP10, 4), "top20": round(RANDOM_TOP20, 4),
                                   "per_number": round(RANDOM_PER_NUMBER, 4)},
            "summary": summarize([]), "rounds": []}


def method_note() -> dict:
    return {
        "model": "pooled logistic regression (monitor/ml.py, 5 features, 70 epochs)",
        "features": ["최근 20회 빈도", "최근 100회 빈도", "최근 300회 빈도", "미출현 간격", "직전 회차 출현"],
        "training_rule": "각 회차의 예측은 그 회차 직전까지의 당첨번호만 학습합니다 (training_end = round - 1).",
        "hits_rule": "적중 개수는 본번호 6개 기준이며 보너스 번호는 세지 않습니다.",
        "top10": "ML 점수 상위 10개 (가상 예측, 구매하지 않음)",
        "top20": "ML 점수 상위 20개 (가상 예측, 구매하지 않음)",
        "purchase_rule": "실제 구매는 `purchases.csv`의 `ok` 게임만 세고, ML이 고정한 번호와 자동으로 채워진 번호를 나눠 적중을 셉니다.",
    }


def _rows(path: Path) -> list[dict]:
    try:
        with Path(path).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))
    except (OSError, UnicodeDecodeError):
        return []


def _numbers(text) -> tuple[int, ...]:
    return tuple(sorted(int(n) for n in str(text or "").split()))


def drawn(records) -> dict[int, dict]:
    """`records/draws.csv`의 추첨 결과를 회차별로. 깨진 행은 버린다."""
    result: dict[int, dict] = {}
    for row in _rows(Path(records) / "draws.csv"):
        try:
            round_no = int(row["round"])
            numbers = _numbers(row["numbers"])
            bonus = int(row["bonus"])
        except (KeyError, TypeError, ValueError):
            continue
        if len(numbers) != DRAWN or len(set(numbers + (bonus,))) != 7:
            continue
        result[round_no] = {"round": round_no, "draw_date": row.get("draw_date", ""),
                            "numbers": list(numbers), "bonus": bonus}
    return result


def purchased(records) -> dict[int, list[dict]]:
    """`purchases.csv`의 구매 성공 게임을 회차별로. ML이 고정한 번호도 같이 읽는다."""
    result: dict[int, list[dict]] = {}
    for row in _rows(record_path(records)):
        if (row.get("status") or "").strip() != "ok":
            continue
        try:
            round_no = int(row["round"])
            numbers = _numbers(row.get("numbers"))
            fixed = _numbers(row.get("ml_numbers"))
        except (KeyError, TypeError, ValueError):
            continue
        if len(numbers) != DRAWN:
            continue
        result.setdefault(round_no, []).append({
            "slot": (row.get("slot") or "").strip(), "mode": (row.get("mode") or "").strip(),
            "numbers": list(numbers), "ml_numbers": [n for n in fixed if n in numbers]})
    return result


def predict(rows, round_no: int) -> dict:
    """`round_no` 회차의 가상 Top 10·20. `rows`는 그 회차 직전까지의 당첨번호여야 한다.

    그 직전 회차까지 다 모이지 않았으면(공개 API 실패 등) 있는 데까지만 쓴다. 그래도 목표
    회차의 번호는 학습에 들어가지 않으므로 누수는 없다. 어디까지 썼는지는 `training_end`에 남는다.
    """
    round_no = int(round_no)
    before = tuple(draw for draw in rows if draw.round < round_no)
    model = ml.train(before)
    ranked = [number for number, _ in ml.score(before, model)]
    return {"round": round_no, "status": "predicted", "draw_date": "",
            "training_end": before[-1].round, "training_rounds": len(before),
            "top10": ranked[:TOP10], "top20": ranked[:TOP20]}


def settle(entry: dict, draw: dict, games: list[dict]) -> dict:
    """추첨 결과와 구매 게임으로 적중 수를 채운 항목을 돌려준다. 보너스는 세지 않는다."""
    actual = set(draw["numbers"])
    settled = {**entry, "status": "settled", "draw_date": draw.get("draw_date") or entry.get("draw_date", ""),
               "actual_numbers": list(draw["numbers"]), "bonus": draw.get("bonus"),
               "top10_hits": len(set(entry["top10"]) & actual), "top20_hits": len(set(entry["top20"]) & actual)}
    totals = {key: 0 for key in TOTAL_KEYS}
    rows = []
    for game in games:
        fixed = list(game["ml_numbers"])
        if fixed:
            auto = [n for n in game["numbers"] if n not in fixed]
        elif game["mode"] == "반자동":
            auto = []  # ML 번호가 기록되기 전에 산 게임: 어느 3개가 ML 몫인지 알 수 없다
        else:
            auto = list(game["numbers"])
        ml_hits, auto_hits = len(set(fixed) & actual), len(set(auto) & actual)
        totals["games"] += 1
        if fixed:
            totals["semi_games"] += 1
            totals["ml_picks"] += len(fixed)
            totals["ml_hits"] += ml_hits
            totals["auto_picks"] += len(auto)
            totals["auto_hits"] += auto_hits
        elif game["mode"] == "반자동":
            totals["unknown_picks"] += 1  # 반자동인데 ML 번호가 기록되기 전에 산 게임
        else:
            totals["auto_only_games"] += 1
        rows.append({"slot": game["slot"], "mode": game["mode"], "numbers": game["numbers"],
                     "ml_numbers": fixed, "ml_hits": ml_hits, "auto_numbers": auto, "auto_hits": auto_hits})
    settled["games"] = rows
    settled["purchases"] = totals
    return settled


def summarize(entries: list[dict]) -> dict:
    """정산된 회차의 평균 적중과 구매 누적. 입력은 회차 항목 목록."""
    done = [e for e in entries if e.get("status") == "settled" and e.get("top10_hits") is not None]
    totals = {key: 0 for key in TOTAL_KEYS}
    for entry in done:
        for key, value in (entry.get("purchases") or {}).items():
            if key in totals:
                totals[key] += int(value or 0)
    count = len(done)
    top10 = sum(e["top10_hits"] for e in done) / count if count else 0.0
    top20 = sum(e["top20_hits"] for e in done) / count if count else 0.0
    return {
        "settled_rounds": count,
        "first_round": min((e["round"] for e in done), default=None),
        "last_round": max((e["round"] for e in done), default=None),
        "top10_average": round(top10, 3),
        "top20_average": round(top20, 3),
        "top10_delta": round(top10 - RANDOM_TOP10, 3) if count else 0.0,
        "top20_delta": round(top20 - RANDOM_TOP20, 3) if count else 0.0,
        "purchases": totals,
        "ml_hit_rate": round(totals["ml_hits"] / totals["ml_picks"], 4) if totals["ml_picks"] else None,
        "auto_hit_rate": round(totals["auto_hits"] / totals["auto_picks"], 4) if totals["auto_picks"] else None,
    }


def load(path) -> dict:
    path = Path(path)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_document()
    if not isinstance(document, dict) or not isinstance(document.get("rounds"), list):
        return empty_document()
    document.setdefault("schema", SCHEMA)
    document.pop("summary", None)  # 언제나 지금 항목으로 다시 센다
    return document


def write(path, document: dict, now: datetime | None = None) -> dict:
    path = Path(path)
    entries = sorted({e["round"]: e for e in document.get("rounds", []) if isinstance(e, dict) and "round" in e}.values(),
                     key=lambda e: e["round"])  # 같은 회차가 두 번 있으면 마지막 것을 쓴다
    document = {**document, "schema": SCHEMA,
                "updated_at": (now or datetime.now(timezone.utc)).astimezone(KST).isoformat(timespec="seconds"),
                "method": method_note(), "rounds": entries}
    document["summary"] = summarize(entries)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return document


def _history_rows(loader, target_round: int):
    """`draws.history` 모양의 로더에서 `target_round`까지의 회차를 꺼낸다."""
    rows, _detail = (loader or load_history)(int(target_round))
    return tuple(rows)


def _draw_dict(draw) -> dict:
    return {"round": draw.round, "draw_date": draw.date, "numbers": list(draw.numbers), "bonus": draw.bonus}


def refresh(records, *, path=None, loader=None, backfill: int = 0, now: datetime | None = None) -> tuple[dict, dict]:
    """실험 일지를 지금 기록에 맞춘다. 바뀐 항목이 있을 때만 파일을 다시 쓴다.

    순서: ① 이미 추첨된 회차의 적중 수 채우기 → ② 최근 추첨 회차에 구매가 있는데 항목이 없으면
    만들고 채우기 → ③ 진행 중인(구매만 된) 회차의 예측 만들기 → ④ `backfill` 회차 백테스트.
    학습은 회차마다 한 번씩이라, 평소에는 0~1회(약 2초)만 든다.
    """
    records = Path(records)
    path = Path(path) if path is not None else records / FILE_NAME
    document = load(path)
    draws = drawn(records)
    games = purchased(records)
    entries = {entry["round"]: entry for entry in document["rounds"]}
    report = {"created": [], "settled": [], "backfilled": [], "unchanged": True}

    def add(round_no: int, settle_with: dict | None, rows=None):
        if rows is None:
            rows = _history_rows(loader, round_no - 1)
        entry = predict(rows, round_no)
        entries[round_no] = settle(entry, settle_with, games.get(round_no, [])) if settle_with else entry
        return round_no

    latest = max(draws, default=0)
    for round_no, entry in list(entries.items()):
        if entry.get("status") != "settled" and round_no in draws:
            entries[round_no] = settle(entry, draws[round_no], games.get(round_no, []))
            report["settled"].append(round_no)
    if latest and latest in games and latest not in entries:
        report["created"].append(add(latest, draws[latest]))
    pending = max(games, default=0)
    if pending > latest and pending not in entries:
        report["created"].append(add(pending, None))
    backfill = max(0, int(backfill or 0))
    if backfill:
        # 지난 회차는 `records/draws.csv`에 최근 것만 있으므로, 전체 회차는 히스토리에서 가져온다.
        source = _history_rows(loader, max(latest, pending - 1, 1))
        drawn_so_far = [draw for draw in source if draw.round <= max(latest, pending - 1)]
        for draw in drawn_so_far[-backfill:]:
            if draw.round in entries:
                continue
            try:
                report["backfilled"].append(add(draw.round, _draw_dict(draw), rows=source))
            except ml.HistoryError:
                break  # 그 회차 직전까지의 자료가 모자라면 더 과거로 내려가도 같다.
    report["unchanged"] = not (report["created"] or report["settled"] or report["backfilled"])
    rounds = sorted(entries.values(), key=lambda item: item["round"])
    if report["unchanged"] and path.exists():
        # 바뀐 게 없으면 파일을 건드리지 않는다(불필요한 커밋 방지). 요약만 다시 센다.
        return {**document, "rounds": rounds, "summary": summarize(rounds)}, report
    return write(path, {**document, "rounds": rounds}, now), report


def format_summary(document: dict) -> str:
    """Discord·콘솔 한 줄 요약."""
    s = document["summary"]
    if not s["settled_rounds"]:
        return "🧪 ML 실험 일지: 아직 정산된 회차가 없습니다."
    purchase = ""
    if s["purchases"]["semi_games"]:
        purchase = (f" · 반자동 {s['purchases']['semi_games']}게임 "
                    f"ML {s['purchases']['ml_hits']}/{s['purchases']['ml_picks']} vs "
                    f"자동 {s['purchases']['auto_hits']}/{s['purchases']['auto_picks']}")
    return (f"🧪 ML 실험 일지 · {s['settled_rounds']}회차({s['first_round']}~{s['last_round']}) · "
            f"Top10 평균 {s['top10_average']:.2f}개 / Top20 {s['top20_average']:.2f}개 "
            f"(무작위 기대 {RANDOM_TOP10:.2f} / {RANDOM_TOP20:.2f}){purchase}")


def round_line(entry: dict) -> str:
    """당첨 확인 알림에 덧붙이는 그 회차 한 줄."""
    if entry.get("top10_hits") is None:
        return ""
    return (f"🧪 ML 가상 예측: Top 10 **{entry['top10_hits']}/10** · Top 20 **{entry['top20_hits']}/20** "
            f"(무작위 기대 {RANDOM_TOP10:.2f} / {RANDOM_TOP20:.2f})")


__all__ = ["DEFAULT_BACKFILL", "FILE_NAME", "RANDOM_TOP10", "RANDOM_TOP20", "drawn", "empty_document",
           "format_summary", "load", "predict", "purchased", "refresh", "round_line", "settle", "summarize", "write"]
