"""ML이 고른 번호가 기록(CSV)·JSON 로그·Discord에 남는지 확인한다."""

import contextlib
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from monitor.__main__ import main
from monitor.catchup import format_catchup, catchup
from monitor.purchase import (BUY_URL, RECORD_FIELDS, PurchaseOutcome, append_records, format_purchase,
                              merge_records, read_record_rows, record_rows)
from monitor.selection import AUTO, SEMI, Selection
from monitor.stats import build_stats
from tests import test_catchup as catchup_tests
from tests import test_purchase as purchase_tests
from tests.test_live import response

FIXED_TICKETS = ((7, 14, 21), (3, 19, 44))


def fixed(games):
    """The ML picks `choose()` would return for `games` 게임."""
    return Selection(SEMI, 3, FIXED_TICKETS[:games],
                     {"selection_mode": SEMI, "selection_code": "ml_ready", "semi_count": 3})
AUTO_RUN = Selection(AUTO, 0, detail={"selection_mode": AUTO, "selection_code": "auto_requested"})
OLD_HEADER = ["purchased_at", "round", "status", "slot", "mode", "numbers"]


def buy(games=2, semi=True, dry_run=False, after=None):
    """One purchase through the real request path, with the ML picks scripted."""
    after = [response(purchase_tests.SUCCESS), response({"data": {"userMndp": {"totalAmt": 3000}}})] if after is None else after
    session = purchase_tests.purchase_session(*after)
    selection = fixed(games) if semi else AUTO_RUN
    with patch("monitor.purchase.choose", return_value=selection):
        return purchase_tests.buyer(session).buy("example", "example", games, dry_run)


def write_log(folder, header, rows):
    path = Path(folder) / "purchases.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


class RecordColumnTests(unittest.TestCase):
    def test_each_game_records_the_numbers_the_ml_fixed(self):
        rows = record_rows(buy())
        self.assertEqual([(r["slot"], r["mode"], r["numbers"], r["ml_numbers"]) for r in rows],
                         [("A", "자동", "01 02 04 27 39 44", "07 14 21"),
                          ("B", "반자동", "11 23 25 27 28 45", "03 19 44")])
        self.assertEqual(list(rows[0]), RECORD_FIELDS)

    def test_automatic_games_leave_the_ml_column_empty(self):
        rows = record_rows(buy(semi=False))
        self.assertEqual([r["ml_numbers"] for r in rows], ["", ""])

    def test_a_rejected_row_keeps_every_games_picks(self):
        rejected = buy(after=[response({"result": {"resultMsg": "구매한도 초과"}})])
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual([(r["slot"], r["numbers"], r["ml_numbers"]) for r in record_rows(rejected)],
                         [("", "", "07 14 21 / 03 19 44")])

    def test_an_old_six_column_log_gains_the_column_and_keeps_its_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_log(folder, OLD_HEADER, [["2026-10-09T17:52:46+09:00", "1245", "ok", "A", "자동", "08 09 11 22 23 25"]])
            self.assertEqual(append_records(path, buy()), 2)
            text = path.read_text(encoding="utf-8")
            self.assertEqual(text.splitlines()[0], ",".join(RECORD_FIELDS))
            rows = read_record_rows(path)
            self.assertEqual([(r["round"], r["slot"], r["numbers"], r["ml_numbers"]) for r in rows],
                             [("1245", "A", "08 09 11 22 23 25", ""),
                              ("1245", "A", "01 02 04 27 39 44", "07 14 21"),
                              ("1245", "B", "11 23 25 27 28 45", "03 19 44")])
            # 기존 통계 경로가 같은 파일을 그대로 읽는다.
            self.assertEqual(build_stats(Path(folder))["games"], 3)

    def test_merging_twice_appends_instead_of_duplicating_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_log(folder, OLD_HEADER, [["2026-10-09T17:52:46+09:00", "1245", "ok", "A", "자동", "08 09 11 22 23 25"]])
            append_records(path, buy())
            append_records(path, buy())
            self.assertEqual(len(read_record_rows(path)), 5)

    def test_nothing_to_merge_writes_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "purchases.csv"
            self.assertEqual(merge_records(target, []), 0)
            self.assertFalse(target.exists())


class RecordMergeCommandTests(unittest.TestCase):
    def test_the_run_csv_is_merged_into_an_old_log(self):
        with tempfile.TemporaryDirectory() as folder:
            records = Path(folder) / "records"
            records.mkdir()
            write_log(records, OLD_HEADER, [["2026-10-09T17:52:46+09:00", "1245", "ok", "A", "자동", "08 09 11 22 23 25"]])
            run_rows = Path(folder) / "rows.csv"
            append_records(run_rows, buy())
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["record-merge", str(run_rows), "--records", str(records)]), 0)
            self.assertEqual(json.loads(output.getvalue()), {"merged": 2})
            rows = read_record_rows(records / "purchases.csv")
            self.assertEqual([r["ml_numbers"] for r in rows], ["", "07 14 21", "03 19 44"])

    def test_a_missing_run_csv_merges_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            records = Path(folder) / "records"
            records.mkdir()
            write_log(records, OLD_HEADER, [])
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["record-merge", str(Path(folder) / "missing.csv"), "--records", str(records)]), 0)
            self.assertEqual(json.loads(output.getvalue()), {"merged": 0})
            self.assertEqual(records.joinpath("purchases.csv").read_text(encoding="utf-8").strip(), ",".join(OLD_HEADER))


class DiscordAndLogTests(unittest.TestCase):
    def test_the_purchase_message_shows_the_numbers_the_ml_fixed(self):
        message = format_purchase(buy())
        self.assertIn("🧠 ML이 고른 번호", message)
        self.assertIn("```\nA  07 14 21\nB  03 19 44\n```", message)
        self.assertLessEqual(len(message), 2000)

    def test_an_automatic_purchase_has_no_ml_block(self):
        message = format_purchase(buy(semi=False))
        self.assertNotIn("ML이 고른 번호", message)
        self.assertIn("🎲 자동", message)

    def test_the_public_diagnostic_keeps_no_numbers_but_the_json_log_does(self):
        outcome = buy()
        diagnostic = outcome.diagnostic()
        self.assertNotIn("07 14 21", diagnostic)
        self.assertNotIn("ml_numbers", json.loads(diagnostic))
        log = json.loads(outcome.json_log())
        self.assertEqual(log["ml_numbers"], {"A": "07 14 21", "B": "03 19 44"})
        self.assertEqual(log["ml_numbers_summary"], "07 14 21 / 03 19 44")
        self.assertEqual((log["status"], log["purchased"], log["code"]), ("ok", 2, "purchase_verified"))
        self.assertNotIn("3000", outcome.json_log())  # 잔액은 어느 로그에도 넣지 않는다

    def test_a_dry_run_logs_the_planned_numbers_without_posting_them(self):
        outcome = buy(games=1, dry_run=True, after=[])
        self.assertEqual(outcome.status, "dry_run")
        self.assertEqual(json.loads(outcome.json_log())["ml_numbers"], {"A": "07 14 21"})
        self.assertNotIn("ML이 고른 번호", format_purchase(outcome))

    def test_an_automatic_run_log_has_no_ml_key(self):
        self.assertNotIn("ml_numbers", json.loads(buy(semi=False).json_log()))

    def test_the_json_log_flag_prints_the_numbers_and_diagnostic_does_not(self):
        planned = PurchaseOutcome("2026-11-30T08:55:00+09:00", "dry_run", "game_page", "purchase_ready", 1, 1253,
                                  sources={"selection_mode": SEMI, "semi_count": 3}, ml_numbers=((7, 14, 21),))

        def fake_buy(games, dry_run=False, on_retry=None, semi_count=3):
            return planned

        with patch("monitor.purchase.buy_with_retry", fake_buy):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["buy", "--json-log"]), 0)
            self.assertEqual(json.loads(output.getvalue())["ml_numbers"], {"A": "07 14 21"})
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["buy", "--diagnostic"]), 0)
            self.assertNotIn("ml_numbers", json.loads(output.getvalue()))


class CatchupRecordTests(unittest.TestCase):
    def top_up(self, records_path, amount=6000):
        after = [response(catchup_tests.success(1)), response({"data": {"userMndp": {"totalAmt": amount - 1000}}})]
        session = catchup_tests.session(amount, *after)
        with patch("monitor.catchup.choose", return_value=fixed(1)):
            return catchup(catchup_tests.buyer(session), "example", "example", records_path,
                           now=catchup_tests.SATURDAY_10)

    def test_a_top_up_records_and_reports_its_ml_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = catchup_tests.write_records(folder, catchup_tests.rows("1252", cooked=4))
            outcome = self.top_up(path)
            self.assertEqual((outcome.status, outcome.ml_numbers), ("ok", ((7, 14, 21),)))
            message = format_catchup(outcome)
            self.assertIn("🧠 ML이 고른 번호", message)
            self.assertIn("```\nA  07 14 21\n```", message)
            target = Path(folder) / "rows.csv"
            append_records(target, outcome)
            row = read_record_rows(target)[0]
            self.assertEqual((row["round"], row["slot"], row["numbers"], row["ml_numbers"]),
                             ("1252", "A", "01 02 04 27 39 44", "07 14 21"))
            self.assertEqual(json.loads(outcome.json_log())["ml_numbers"], {"A": "07 14 21"})


if __name__ == "__main__":
    unittest.main()
