"""Offline fixture import, local record display and explicit live commands."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

from .balance import BalanceResult, format_notification
from .records import append_result, read_results


def experiment_line(records: Path, round_no: int | None = None) -> str:
    """ML 실험 일지를 지금 기록에 맞추고, 물어본 회차의 한 줄(없으면 빈 문자열)을 돌려준다.

    실험 일지는 부가 기록이므로 실패해도 구매·당첨 기록 처리를 막지 않는다. 숫자 없이
    예외 이름만 stderr에 남긴다.
    """
    try:
        from .ml_experiment import refresh, round_line
        document, _report = refresh(records)
    except Exception as error:  # noqa: BLE001 — 실험 일지 실패가 본 작업을 막으면 안 된다.
        print(f"ML 실험 일지 갱신 실패: {type(error).__name__}", file=sys.stderr)
        return ""
    if round_no is None:
        return ""
    entry = next((item for item in document.get("rounds", []) if item.get("round") == int(round_no)), None)
    return round_line(entry) if entry else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="모의 JSON 결과와 로컬 기록을 확인합니다.")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="모의 JSON으로 알림 문구 미리보기")
    demo.add_argument("fixture", type=Path)
    demo.add_argument("--db", type=Path, help="지정하면 정규화한 결과를 로컬 DB에 기록")
    records = commands.add_parser("records", help="로컬 기록 읽기 전용 조회")
    records.add_argument("db", type=Path)
    live = commands.add_parser("live", help="명시적으로 로그인해 잔액만 조회")
    live.add_argument("--diagnostic", action="store_true", help="금액 없이 단계·진단 코드만 출력")
    live.add_argument("--db", type=Path, help="지정하면 조회 결과를 로컬 DB에 기록")
    live.add_argument("--notify", action="store_true", help="조회 결과를 Discord로 전송 (성공 시 실제 잔액 포함)")
    buy = commands.add_parser("buy", help="로또6/45 자동번호 구매 (시도당 구매 요청 1회, 구매 전 실패만 재시도)")
    buy.add_argument("--games", type=int, default=1, choices=range(1, 6), help="구매할 게임 수 1~5 (기본 1)")
    buy.add_argument("--dry-run", action="store_true", help="로그인·회차 확인까지만 하고 구매 요청은 보내지 않음")
    buy.add_argument("--json-log", action="store_true",
                     help="ML이 고른 번호까지 담은 JSON 로그를 출력 (로컬·비공개 기록용)")
    buy.add_argument("--diagnostic", action="store_true", help="번호·잔액 없이 단계·진단 코드만 출력")
    buy.add_argument("--notify", action="store_true", help="결과를 Discord로 전송 (성공 시 번호·잔액 포함)")
    buy.add_argument("--record", type=Path, help="구매 요청을 보낸 경우 회차·번호를 CSV에 추가 (잔액 제외)")
    buy.add_argument("--semi-count", type=int, default=3, choices=range(1, 6),
                     help="게임마다 ML이 고정할 번호 수 (기본 3, 나머지는 자동)")
    buy.add_argument("--auto", action="store_true", help="ML 반자동 대신 전부 자동(genType 0)으로 구매")
    top_up = commands.add_parser("catchup", help="토요일 보충 구매: 이번 회차 5게임 한도까지 예치금 범위에서 채움")
    top_up.add_argument("--records", type=Path, default=Path("records"), help="구매 기록 폴더 또는 CSV (기본 records)")
    top_up.add_argument("--dry-run", action="store_true", help="잔액·회차·부족 수량까지 확인하고 구매 요청은 보내지 않음")
    top_up.add_argument("--json-log", action="store_true",
                        help="ML이 고른 번호까지 담은 JSON 로그를 출력 (로컬·비공개 기록용)")
    top_up.add_argument("--diagnostic", action="store_true", help="번호·잔액 없이 단계·진단 코드·건수만 출력")
    top_up.add_argument("--notify", action="store_true", help="결과를 Discord로 전송 (성공 시 번호·잔액 포함)")
    top_up.add_argument("--record", type=Path, help="구매 요청을 보낸 경우 회차·번호를 CSV에 추가 (잔액 제외)")
    top_up.add_argument("--semi-count", type=int, default=3, choices=range(1, 6),
                        help="게임마다 ML이 고정할 번호 수 (기본 3, 나머지는 자동)")
    top_up.add_argument("--auto", action="store_true", help="ML 반자동 대신 전부 자동(genType 0)으로 보충 구매")
    draw = commands.add_parser("check", help="공개 당첨번호와 records/purchases.csv를 대조 (로그인 없음)")
    draw.add_argument("--round", type=int, help="확인할 회차 (기본: 가장 최근 추첨 회차)")
    draw.add_argument("--records", type=Path, default=Path("records"), help="구매 기록 폴더 (기본 records)")
    draw.add_argument("--save", action="store_true", help="당첨번호와 게임별 결과를 records/에 추가")
    draw.add_argument("--diagnostic", action="store_true", help="번호 없이 상태·진단 코드만 출력")
    draw.add_argument("--notify", action="store_true", help="결과를 Discord로 전송 (이미 기록된 회차는 전송 안 함)")
    stats = commands.add_parser("stats", help="records/의 구매·당첨 기록으로 통계 생성")
    stats.add_argument("--records", type=Path, default=Path("records"), help="기록 폴더 (기본 records)")
    stats.add_argument("--output", type=Path, help="Markdown 출력 경로 (기본 records/STATS.md)")
    experiment = commands.add_parser("ml-experiment", help="ML Top 10·20 가상 예측 실험 일지 갱신")
    experiment.add_argument("--records", type=Path, default=Path("records"), help="기록 폴더 (기본 records)")
    experiment.add_argument("--output", type=Path, help="JSON 출력 경로 (기본 records/ml_experiment.json)")
    experiment.add_argument("--backfill", type=int, default=0,
                            help="최근 N회차를 직전 자료만으로 백테스트해 채움 (예: 30)")
    experiment.add_argument("--json", action="store_true", help="요약과 바뀐 항목을 JSON으로 출력")
    merge = commands.add_parser("record-merge", help="구매 실행이 남긴 기록 CSV를 purchases.csv에 합침 (열 변경 호환)")
    merge.add_argument("rows", type=Path, help="구매 job이 --record로 만든 CSV")
    merge.add_argument("--records", type=Path, default=Path("records"), help="기록 폴더 또는 CSV (기본 records)")
    commands.add_parser("notify-test", help="실제 계정·금액 없는 고정 Discord 테스트 메시지 전송")
    args = parser.parse_args(argv)
    try:
        if args.command == "notify-test":
            from .discord import send_message, test_message
            delivery = send_message(os.environ.get("DISCORD_WEBHOOK_URL", ""), test_message())
            print(json.dumps({"delivery": delivery.code}))
            return 0 if delivery.ok else 1
        if args.command == "buy":
            from .purchase import append_records, buy_with_retry, format_purchase

            def report_retry(failed_attempt, failed, wait):
                # 공개 Actions 로그: 중간 실패는 진단 값만 남기고, 알림은 마지막 결과에만 보낸다.
                if args.diagnostic:
                    print(json.dumps({"retry": failed_attempt, "status": failed.status,
                                      "stage": failed.stage, "code": failed.code,
                                      "retry_in_seconds": int(wait)}))
                else:
                    print(f"{failed_attempt}번째 시도 실패(구매 요청 전 · {failed.code}) — {int(wait)}초 후 재시도")

            outcome = buy_with_retry(args.games, args.dry_run, on_retry=report_retry,
                                     semi_count=0 if args.auto else args.semi_count)
            if args.record is not None:
                append_records(args.record, outcome)
            if args.json_log:
                print(outcome.json_log())
            else:
                print(outcome.diagnostic() if args.diagnostic else format_purchase(outcome))
            if args.notify:
                from .discord import send_message
                delivery = send_message(os.environ.get("DISCORD_WEBHOOK_URL", ""), format_purchase(outcome))
                print(json.dumps({"delivery": delivery.code}))
                if not delivery.ok:
                    return 1
            return 0 if outcome.ok else 1
        if args.command == "catchup":
            from .catchup import catchup_with_retry, format_catchup
            from .purchase import append_records

            def report_top_up_retry(failed_attempt, failed, wait):
                # 구매 요청 전 중간 실패는 진단 값만 남기고, 알림은 마지막 결과에만 보낸다.
                if args.diagnostic:
                    print(json.dumps({"retry": failed_attempt, "status": failed.status,
                                      "stage": failed.stage, "code": failed.code,
                                      "retry_in_seconds": int(wait)}))
                else:
                    print(f"{failed_attempt}번째 시도 실패(구매 요청 전 · {failed.code}) — {int(wait)}초 후 재시도")

            outcome = catchup_with_retry(args.records, args.dry_run, on_retry=report_top_up_retry,
                                         semi_count=0 if args.auto else args.semi_count)
            if args.record is not None:
                append_records(args.record, outcome)
            if args.json_log:
                print(outcome.json_log())
            else:
                print(outcome.diagnostic() if args.diagnostic else format_catchup(outcome))
            if args.notify:
                from .discord import send_message
                delivery = send_message(os.environ.get("DISCORD_WEBHOOK_URL", ""), format_catchup(outcome))
                print(json.dumps({"delivery": delivery.code}))
                if not delivery.ok:
                    return 1
            return 0 if outcome.ok else 1
        if args.command == "check":
            from .winning import check_from_environment, format_check, save_check
            outcome = check_from_environment(args.records, args.round)
            message = format_check(outcome)
            if args.save and outcome.status == "ok":
                from .stats import format_stats_summary, write_stats
                save_check(args.records, outcome)
                # 당첨번호가 기록된 뒤에야 그 회차의 적중 수를 셀 수 있다.
                line = experiment_line(args.records, outcome.round)
                head, footer = message.rsplit("\n", 1)
                stats_line = format_stats_summary(write_stats(args.records))
                if line and len(message) + len(line) < 1900:  # Discord 메시지 상한 안에서만 덧붙인다.
                    stats_line = f"{stats_line}\n{line}"
                message = f"{head}\n{stats_line}\n{footer}"
            print(outcome.diagnostic() if args.diagnostic else message)
            if args.notify and outcome.status != "already_recorded":
                from .discord import send_message
                delivery = send_message(os.environ.get("DISCORD_WEBHOOK_URL", ""), message)
                print(json.dumps({"delivery": delivery.code}))
                if not delivery.ok:
                    return 1
            return 1 if outcome.status == "error" else 0
        if args.command == "stats":
            from .stats import format_stats_summary, write_stats
            print(format_stats_summary(write_stats(args.records, args.output)))
            # 구매·당첨 기록을 커밋하는 job이 부르는 명령이라, 여기서 실험 일지도 따라 갱신한다.
            experiment_line(args.records)
            return 0
        if args.command == "ml-experiment":
            from .ml_experiment import format_summary, refresh
            documents, report = refresh(args.records, path=args.output or args.records / "ml_experiment.json",
                                        backfill=args.backfill)
            if args.json:
                print(json.dumps({"created": report["created"], "settled": report["settled"],
                                  "backfilled": report["backfilled"], "summary": documents["summary"]},
                                 ensure_ascii=False))
            else:
                print(format_summary(documents))
            return 0
        if args.command == "record-merge":
            from .purchase import merge_record_files, record_path
            print(json.dumps({"merged": merge_record_files(record_path(args.records), args.rows)}))
            return 0
        if args.command == "live":
            from .live import read_account
            outcome = read_account()
            if args.db is not None:
                append_result(args.db, outcome.result)
            print(outcome.diagnostic() if args.diagnostic else format_notification(outcome.result))
            if args.notify:
                from .discord import send_message
                from .balance import format_balance_alert
                delivery = send_message(os.environ.get("DISCORD_WEBHOOK_URL", ""), format_balance_alert(outcome.result, outcome.stage, outcome.code, outcome.reason))
                print(json.dumps({"delivery": delivery.code}))
                if not delivery.ok:
                    return 1
            return 0 if outcome.result.status == "ok" else 1
        if args.command == "records":
            for result in read_results(args.db):
                print(format_notification(result))
            return 0
        result = BalanceResult.from_dict(json.loads(args.fixture.read_text(encoding="utf-8")))
        if args.db is not None:
            append_result(args.db, result)
        print(format_notification(result))
        return 0 if result.status == "ok" else 1
    except (OSError, ValueError, TypeError, sqlite3.Error):
        # Do not echo raw input, database errors, or account response content.
        print("입력 또는 로컬 기록 처리에 실패했습니다. 파일과 형식을 확인하세요.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
