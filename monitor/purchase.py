"""Opt-in Lotto 6/45 automatic purchase. One purchase request per try; only failures before
that request are retried, so a lost response can never buy twice."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import csv
import json
import os
from pathlib import Path
import re
import time

from .balance import KST, GAME_PRICE_KRW, WEEKLY_GAME_LIMIT, footer_time as _footer_time
from .balance import shortage_lines as balance_shortage_lines
from .ml import DEFAULT_SEMI_COUNT
from .reasons import explain
from .selection import Selection, choose, format_numbers, game_params
from .live import BalanceReader, ReadFailure, encrypt_credentials, transport_code


GAME_ORIGIN = "https://ol.dhlottery.co.kr"
ORIGIN_MAIN = "https://www.dhlottery.co.kr/main"
GAME_PAGE = GAME_ORIGIN + "/olotto/game/game645.do"
READY_URL = GAME_ORIGIN + "/olotto/game/egovUserReadySocket.json"
BUY_URL = GAME_ORIGIN + "/olotto/game/execBuy.do"
ROUND_API = "/lt645/selectThsLt645Info.do"
SLOTS = "ABCDE"
SLOT_LIMIT = WEEKLY_GAME_LIMIT  # 인터넷 구매는 회차당 5게임(5,000원)까지
RECORD_NAME = "purchases.csv"
MODES = {"1": "수동", "2": "반자동", "3": "자동"}
# A failure that says "come back later" rather than "this request is wrong": retried as `unavailable`.
UNAVAILABLE_CODES = frozenset({
    "credentials_missing", "access_denied", "rate_limited", "authentication_unverified", "html_instead_of_json",
    "balance_missing", "login_rejected", "password_change_notice", "password_notice_defer_failed",
    "wrong_credentials", "account_locked", "dormant_account",
})
GAME_HEADERS = {"Origin": GAME_ORIGIN, "Referer": GAME_PAGE}
XHR_HEADERS = {**GAME_HEADERS, "X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*; q=0.01"}


@dataclass(frozen=True)
class Game:
    slot: str
    mode: str
    numbers: tuple[int, ...]


def record_path(records) -> Path:
    """The purchase log for a records folder, or the CSV path itself."""
    path = Path(records)
    if path.is_dir() or (not path.exists() and path.suffix != ".csv"):
        return path / RECORD_NAME
    return path


def ml_picks(ml_numbers: tuple[tuple[int, ...], ...]) -> list[tuple[str, tuple[int, ...]]]:
    """(slot, numbers) for each game whose numbers the ML fixed, in request order."""
    return [(SLOTS[index], numbers) for index, numbers in enumerate(ml_numbers or ())
            if numbers and index < len(SLOTS)]


def ml_summary(ml_numbers: tuple[tuple[int, ...], ...]) -> str:
    """Every game's fixed numbers on one line: `07 14 21 / 03 19 44`."""
    return " / ".join(format_numbers(numbers) for _, numbers in ml_picks(ml_numbers))

def parse_game(value: object) -> Game:
    """Parse "A|01|02|04|27|39|443": the last field carries the mode code after the number."""
    if not isinstance(value, str):
        raise ValueError("invalid_game")
    parts = value.split("|")
    if len(parts) != 7 or parts[0] not in SLOTS or len(parts[-1]) < 2:
        raise ValueError("invalid_game")
    try:
        numbers = tuple(int(n) for n in parts[1:-1] + [parts[-1][:-1]])
    except ValueError:
        raise ValueError("invalid_game") from None
    if len(set(numbers)) != 6 or not all(1 <= n <= 45 for n in numbers):
        raise ValueError("invalid_game")
    return Game(parts[0], MODES.get(parts[-1][-1], "자동"), numbers)


def input_values(html: str) -> dict:
    values = {}
    for tag in re.findall(r"<input\b[^>]*>", html, flags=re.IGNORECASE):
        attrs = dict((k.lower(), v) for k, v in re.findall(r"""([\w-]+)\s*=\s*["']([^"']*)["']""", tag))
        if "id" in attrs and "value" in attrs:
            values[attrs["id"]] = attrs["value"].strip()
    return values


def next_draw_dates(now: datetime) -> tuple[str, str]:
    # Same fallback the previous purchase script used when the game page omits the dates.
    today = now.astimezone(KST).date()
    draw = today + timedelta(days=(5 - today.weekday()) % 7)
    return draw.isoformat(), (draw + timedelta(days=366)).isoformat()


@dataclass(frozen=True)
class PurchaseOutcome:
    observed_at: str
    status: str  # ok | dry_run | rejected | unconfirmed | unavailable | error
    stage: str
    code: str
    requested: int
    round: int | None = None
    games: tuple[Game, ...] = field(default=())
    balance_krw: int | None = None
    remote_message: str | None = None
    sources: dict = field(default_factory=dict)
    # 게임별로 ML이 고정해 요청한 번호(반자동일 때만, 요청 순서 = 슬롯 순서).
    ml_numbers: tuple[tuple[int, ...], ...] = field(default=())

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "dry_run")

    def fields(self) -> dict:
        return {"status": self.status, "stage": self.stage, "code": self.code,
                "requested": self.requested, "purchased": len(self.games), **self.sources}

    def diagnostic(self) -> str:
        # Numbers, balance, account and remote text stay out of (public) Actions logs.
        return json.dumps(self.fields())

    def json_log(self) -> str:
        """JSON run log that also keeps the numbers the ML fixed (local and record use only).

        `--diagnostic` is printed to a public Actions log by the scheduled workflows, so it
        stays number-free; this log is what a local run prints with `--json-log`.
        """
        return json_log_with_numbers(self.fields(), self.ml_numbers)


def json_log_with_numbers(fields: dict, ml_numbers: tuple[tuple[int, ...], ...]) -> str:
    """`fields` plus the ML-fixed numbers per slot and a one-line summary."""
    data = dict(fields)
    picks = ml_picks(ml_numbers)
    if picks:
        data["ml_numbers"] = {slot: format_numbers(numbers) for slot, numbers in picks}
        data["ml_numbers_summary"] = ml_summary(ml_numbers)
    return json.dumps(data)


def _footer(outcome: PurchaseOutcome) -> str:
    return _footer_time(outcome.observed_at)


def format_purchased_games(games: tuple[Game, ...]) -> list[str]:
    """Numbers in a code block so they line up like a printed ticket."""
    lines = ["```"]
    lines += [f"{g.slot}  {g.mode}  " + "  ".join(f"{n:02d}" for n in g.numbers) for g in games]
    lines.append("```")
    return lines


def format_ml_picks(ml_numbers: tuple[tuple[int, ...], ...], status: str) -> list[str]:
    """The numbers the ML fixed for each 반자동 game, as a second ticket-shaped block.

    Only a completed purchase shows them: a 점검 실행 bought nothing, and the run log
    (`--json-log`) keeps the planned numbers without posting them to Discord.
    """
    picks = ml_picks(ml_numbers)
    if not picks or status != "ok":
        return []
    lines = ["🧠 ML이 고른 번호", "```"]
    lines += [f"{slot}  {format_numbers(numbers)}" for slot, numbers in picks]
    lines.append("```")
    return lines


def selection_summary(sources: dict) -> str:
    """One Discord line describing how this run chose numbers (never printed to Actions logs)."""
    sources = sources or {}
    if sources.get("selection_mode") == "semi":
        count = sources.get("semi_count", DEFAULT_SEMI_COUNT)
        text = f"🧠 ML 반자동 · 게임마다 {count}개 번호 고정"
        rounds, last = sources.get("ml_rounds"), sources.get("ml_last_round")
        if rounds and last:
            text += f" (과거 {rounds:,}회 학습 · {last}회까지)"
        return text
    if sources.get("selection_mode") == "auto":
        return "🎲 자동 · 이번 게임은 전부 자동으로 구매"
    return ""


def semi_fallback_hint(sources: dict) -> str:
    """Next step to offer when a 반자동 request was rejected (the site may not accept genType 2)."""
    if (sources or {}).get("selection_mode") != "semi":
        return ""
    return "반자동 형식이 원인이라면 `buy --auto`(또는 `catchup --auto`)로 전환해 다시 실행하면 자동으로 구매합니다."


def format_purchase(outcome: PurchaseOutcome) -> str:
    """Discord markdown; numbers are aligned in a code block so they read like a ticket."""
    round_label = f"{outcome.round}회" if outcome.round else "회차 미확인"
    selection_line = selection_summary(outcome.sources)
    if outcome.status == "ok":
        lines = [f"🎟️ **로또6/45 {round_label} · {len(outcome.games)}게임 구매 완료** ({len(outcome.games) * GAME_PRICE_KRW:,}원)"]
        lines += [selection_line] if selection_line else []
        lines += format_purchased_games(outcome.games)
        lines += format_ml_picks(outcome.ml_numbers, outcome.status)
        lines.append(f"💰 남은 잔액 **{outcome.balance_krw:,}원**" if outcome.balance_krw is not None else "💰 남은 잔액 확인 불가")
        lines += balance_shortage_lines(outcome.balance_krw)
    elif outcome.status == "dry_run":
        lines = [f"🧪 **점검 실행 · {round_label} 구매 준비 확인**"]
        lines += [selection_line] if selection_line else []
        lines.append("실제 구매는 하지 않았습니다.")
    elif outcome.status == "unconfirmed":
        lines = [f"⚠️ **구매 결과 미확인 · {round_label}**", "구매가 처리됐을 수 있습니다. 재실행 전에 동행복권 구매 내역을 확인하세요.", "원인: " + explain(outcome.code, outcome.stage), f"진단 코드 `{outcome.code}`"]
    elif outcome.status == "rejected":
        lines = [f"❌ **구매 거절 · {round_label}**", "원인: " + explain(outcome.code, outcome.stage)]
        if outcome.remote_message:
            lines.append("사유: " + outcome.remote_message.replace("`", "'"))
        lines.append(f"진단 코드 `{outcome.code}`")
        hint = semi_fallback_hint(outcome.sources)
        if hint:
            lines.append(hint)
    else:
        lines = ["🚫 **구매 실패** (구매 요청 전 중단)", "원인: " + explain(outcome.code, outcome.stage), f"단계 `{outcome.stage}` · 진단 코드 `{outcome.code}`"]
        if outcome.remote_message:
            lines.append("사이트 안내: " + outcome.remote_message.replace("`", "'"))
    lines.append(_footer(outcome))
    return "\n".join(lines)


RECORD_FIELDS = ["purchased_at", "round", "status", "slot", "mode", "numbers", "ml_numbers"]


def record_rows(outcome: PurchaseOutcome) -> list[dict]:
    """Rows for the public purchase log: no balance, account or site message.

    `ml_numbers` is the part of each game the ML fixed (empty for a 자동 game). A
    rejected or unconfirmed row has no slot, so its `ml_numbers` keeps every game's
    picks in request order, separated by ` / `.
    """
    if outcome.status not in ("ok", "rejected", "unconfirmed"):
        return []  # No purchase request was sent.
    base = {"purchased_at": outcome.observed_at, "round": outcome.round or "", "status": outcome.status}
    if not outcome.games:
        return [{**base, "slot": "", "mode": "", "numbers": "",
                 "ml_numbers": ml_summary(outcome.ml_numbers)}]
    by_slot = dict(ml_picks(outcome.ml_numbers))
    rows = []
    for index, game in enumerate(outcome.games):
        fixed = by_slot.get(game.slot)
        if not fixed and index < len(outcome.ml_numbers):
            fixed = outcome.ml_numbers[index]
        rows.append({**base, "slot": game.slot, "mode": game.mode,
                     "numbers": format_numbers(game.numbers),
                     "ml_numbers": format_numbers(fixed or ())})
    return rows


def _record_row(row: dict) -> dict:
    """One row in the current columns; a row recorded before `ml_numbers` existed gets ""."""
    return {name: (row.get(name) or "") for name in RECORD_FIELDS}


def read_record_rows(path) -> list[dict]:
    """Rows of a purchase log, whether its header already has `ml_numbers` or not."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return [_record_row(row) for row in csv.DictReader(handle)]


def merge_records(path, rows) -> int:
    """Add rows to the purchase log under the current header, rewriting it when it changed.

    The log is appended to by the `record` job of each workflow, so rows written before a
    column was added and rows written after it meet in one file. Rewriting to
    `RECORD_FIELDS` keeps every row readable by `stats.py` and `winning.py`.
    """
    rows = [_record_row(row) for row in rows]
    if not rows:
        return 0
    path = Path(path)
    merged = read_record_rows(path) + rows
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=RECORD_FIELDS)
        writer.writeheader()
        writer.writerows(merged)
    return len(rows)


def append_records(path, outcome: PurchaseOutcome) -> int:
    return merge_records(path, record_rows(outcome))


def merge_record_files(target, source) -> int:
    """`record-merge`: add the CSV a purchase run wrote to the committed purchase log."""
    return merge_records(target, read_record_rows(source))


@dataclass(frozen=True)
class PurchasePlan:
    """What `prepare` learned before any purchase request: deposit, round and draw dates."""
    balance_krw: int
    round: int
    direct: str
    draw_date: str
    limit_date: str


class LottoPurchaser(BalanceReader):
    def _share_session_cookies(self) -> None:
        # The login cookie is issued for www; the game server on ol needs the same session.
        jar = self.session.cookies
        for cookie in list(jar):
            if cookie.name in ("JSESSIONID", "WMONID") and not cookie.domain.startswith("."):
                jar.set(cookie.name, cookie.value, domain=".dhlottery.co.kr", path="/")

    def _current_round(self, page: dict) -> tuple[int, str]:
        if page.get("curRound", "").isdigit():
            return int(page["curRound"]), "page"
        payload = self._json(self._request("GET", ROUND_API, extra_headers={"X-Requested-With": "XMLHttpRequest"}))
        data = payload.get("data") if isinstance(payload, dict) else None
        result = data.get("result") if isinstance(data, dict) else None
        value = result.get("ltEpsd") if isinstance(result, dict) else None
        if not str(value or "").isdigit():
            raise ReadFailure("round_missing")
        return int(value), "api"

    def prepare(self, username: str, password: str) -> PurchasePlan:
        """Log in (which proves itself by reading the deposit), then read the on-sale round.

        Everything here happens *before* a purchase request, so a failure may be retried.
        """
        balance = self.login(username, password)
        self._share_session_cookies()
        self.stage = "ready_socket"
        ready = self._json(self._request("POST", READY_URL, extra_headers=XHR_HEADERS))
        direct = ready.get("ready_ip") if isinstance(ready, dict) else None
        if not isinstance(direct, str) or not direct:
            raise ReadFailure("ready_ip_missing")
        self.stage = "game_page"
        page = input_values(self._request("GET", GAME_PAGE, extra_headers={"Referer": ORIGIN_MAIN}).text)
        round_no, round_source = self._current_round(page)
        draw_date, limit_date = page.get("ROUND_DRAW_DATE"), page.get("WAMT_PAY_TLMT_END_DT")
        dates_source = "page"
        if not draw_date or not limit_date:
            draw_date, limit_date = next_draw_dates(datetime.now(timezone.utc))
            dates_source = "computed"
        self.detail = {**self.detail, "round_source": round_source, "dates_source": dates_source}
        return PurchasePlan(balance, round_no, direct, draw_date, limit_date)

    def submit(self, plan: PurchasePlan, games: int, observed: str,
               selection: Selection | None = None) -> PurchaseOutcome:
        """Send the one purchase request. Never retried, here or by a retry wrapper."""
        self.stage = "purchase"
        data = {
            "round": str(plan.round),
            "direct": plan.direct,
            "nBuyAmount": str(GAME_PRICE_KRW * games),
            "param": json.dumps(game_params(games, selection)),
            "ROUND_DRAW_DATE": plan.draw_date,
            "WAMT_PAY_TLMT_END_DT": plan.limit_date,
            "gameCnt": str(games),
            "saleMdaDcd": "10",
        }
        failed = lambda status, code, **kw: PurchaseOutcome(observed, status, self.stage, code, games,
                                                            ml_numbers=selection.tickets if selection else (), **kw)
        sources = {**self.detail, **(selection.detail if selection else {})}
        try:
            # Never retried (here or by with_retry): a lost response may still mean the ticket was bought.
            response = self._request("POST", BUY_URL, data=data, extra_headers={**XHR_HEADERS, "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
            if getattr(response, "encoding", None) == "ISO-8859-1":
                response.encoding = "euc-kr"
            body = self._json(response)
        except ReadFailure as failure:
            return failed("unconfirmed", failure.code, round=plan.round, sources=sources)
        except Exception as error:
            return failed("unconfirmed", transport_code(error), round=plan.round, sources=sources)
        result = body.get("result") if isinstance(body, dict) else None
        if not isinstance(result, dict):
            return failed("unconfirmed", "unexpected_purchase_response", round=plan.round, sources=sources)
        if str(result.get("resultMsg", "")).upper() != "SUCCESS":
            message = str(result.get("resultMsg") or "")[:200] or None
            return failed("rejected", "purchase_rejected", round=plan.round, remote_message=message, sources=sources)
        try:
            bought = tuple(parse_game(v) for v in result.get("arrGameChoiceNum") or [])
            bought_round = int(result.get("buyRound") or plan.round)
        except (ValueError, TypeError):
            return failed("unconfirmed", "unreadable_tickets", round=plan.round, sources=sources)
        if not bought:
            return failed("unconfirmed", "unreadable_tickets", round=plan.round, sources=sources)
        try:
            balance = self.read_balance()
        except Exception:
            balance = None  # The purchase itself succeeded; the balance is informational.
        return PurchaseOutcome(observed, "ok", "purchase", "purchase_verified", games, bought_round, bought, balance,
                               sources=sources, ml_numbers=selection.tickets if selection else ())

    def buy(self, username: str, password: str, games: int, dry_run: bool = False,
            semi_count: int = DEFAULT_SEMI_COUNT) -> PurchaseOutcome:
        now = datetime.now(timezone.utc)
        observed = now.astimezone(KST).isoformat(timespec="seconds")
        failed = lambda status, code, **kw: PurchaseOutcome(observed, status, self.stage, code, games, **kw)
        if not 1 <= games <= SLOT_LIMIT:
            return failed("error", "invalid_game_count")
        try:
            plan = self.prepare(username, password)
        except ReadFailure as failure:
            return failed("unavailable" if failure.code in UNAVAILABLE_CODES else "error",
                          failure.code, remote_message=self.reason, sources=self.detail)
        except Exception as error:
            return failed("error", transport_code(error))
        # 번호 고르기는 구매 요청 전에 끝난다. 실패하면 자동으로 폴백하고 구매는 계속한다.
        selection = choose(plan.round, games, semi_count)
        self.detail = {**self.detail, **selection.detail}
        if dry_run:
            return PurchaseOutcome(observed, "dry_run", self.stage, "purchase_ready", games, plan.round,
                                   sources=dict(self.detail), ml_numbers=selection.tickets)
        return self.submit(plan, games, observed, selection)


def buy_from_environment(games: int, dry_run: bool = False, semi_count: int = DEFAULT_SEMI_COUNT) -> PurchaseOutcome:
    username, password = os.environ.get("LOTTO_USERNAME", ""), os.environ.get("LOTTO_PASSWORD", "")
    if not username or not password:
        return LottoPurchaser(None).buy(username, password, games, dry_run, semi_count)
    try:
        import requests
        import Crypto.Cipher.PKCS1_v1_5
    except ImportError:
        observed = datetime.now(KST).isoformat(timespec="seconds")
        return PurchaseOutcome(observed, "error", "dependencies", "dependencies_missing", games)
    with requests.Session() as session:
        return LottoPurchaser(session, encrypt_credentials).buy(username, password, games, dry_run, semi_count)


DEFAULT_ATTEMPTS = 3  # 최초 1회 + 재시도 2회
DEFAULT_RETRY_DELAY = 60.0
# 워크플로 timeout-minutes: 5 안에서 설치·기록 단계까지 여유를 남기도록 재시도에 쓰는 시간을 제한한다.
RETRY_BUDGET_SECONDS = 200.0

# 다시 시도해도 결과가 같은 실패, 또는 반복 입력하면 계정이 잠길 수 있는 실패는 재시도하지 않는다.
NO_RETRY_CODES = frozenset({
    "invalid_game_count",
    "credentials_missing",
    "dependencies_missing",
    "wrong_credentials",
    "account_locked",
    "dormant_account",
    "login_rejected",
    "password_change_notice",
    "password_notice_defer_failed",
    "authentication_unverified",
    "invalid_rsa_key",
})


def retryable(outcome: PurchaseOutcome) -> bool:
    """구매 요청이 아직 나가지 않은 일시적 실패만 재시도 대상으로 본다.

    구매 POST는 단계를 ``purchase``로 바꾼 뒤에만 나간다. 그러므로 구매 단계의 결과
    (``unconfirmed``·``rejected``·``ok``)는 응답을 잃었더라도 티켓이 이미 구매됐을 수 있어
    절대 재시도하지 않는다.
    """
    if outcome.status not in ("error", "unavailable"):
        return False
    if outcome.stage == "purchase":
        return False  # 방어적 확인: 구매 요청 이후 결과는 어떤 경우에도 재시도 금지.
    return outcome.code not in NO_RETRY_CODES


def with_retry(run, *, attempts: int = DEFAULT_ATTEMPTS, delay: float = DEFAULT_RETRY_DELAY,
               budget: float = RETRY_BUDGET_SECONDS, sleep=None, clock=None, on_retry=None):
    """Call `run()` again only while the result is a failure before any purchase request.

    A lost purchase response may still mean the ticket was bought, so `retryable` refuses
    every result whose request already went out. Retrying therefore cannot buy twice.
    """
    pause = sleep or time.sleep
    now = clock or time.monotonic
    started = now()
    try_started = started
    outcome = run()
    last_cost = now() - try_started
    for number in range(2, attempts + 1):
        if not retryable(outcome):
            return outcome
        # 남은 시간이 다음 시도에 모자라면 워크플로 제한을 넘기지 않도록 여기서 멈춘다.
        if now() - started + delay + last_cost >= budget:
            return outcome
        if on_retry is not None:
            on_retry(number - 1, outcome, delay)
        pause(delay)
        try_started = now()
        outcome = run()
        last_cost = now() - try_started
    return outcome


def buy_with_retry(games: int, dry_run: bool = False, *, attempts: int = DEFAULT_ATTEMPTS,
                   delay: float = DEFAULT_RETRY_DELAY, budget: float = RETRY_BUDGET_SECONDS,
                   attempt=None, sleep=None, clock=None, on_retry=None,
                   semi_count: int = DEFAULT_SEMI_COUNT) -> PurchaseOutcome:
    """구매 요청 전 단계에서 실패했을 때만 같은 실행 안에서 다시 시도한다.

    시도마다 새 세션으로 로그인 → 준비 서버 → 회차 확인 → 번호 고르기 → 구매 요청 1회를 처음부터 진행한다.
    구매 요청이 나간 뒤의 결과는 재시도하지 않으므로 중복 구매가 생기지 않는다.
    중간 실패는 ``on_retry``로만 알리고(로그), 최종 결과 하나를 호출자에게 돌려준다.
    """
    if attempt is None:
        run = lambda: buy_from_environment(games, dry_run, semi_count)  # noqa: E731
    else:
        run = lambda: attempt(games, dry_run)  # noqa: E731
    return with_retry(run, attempts=attempts, delay=delay, budget=budget,
                      sleep=sleep, clock=clock, on_retry=on_retry)
