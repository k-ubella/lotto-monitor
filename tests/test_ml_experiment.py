"""ML 가상 예측(Top 10·20) 실험 일지: 누수 없는 학습, 적중 계산, 자동 갱신 확인."""

import contextlib
import csv
from datetime import date, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from monitor import ml, ml_experiment as experiment
from monitor.__main__ import experiment_line, main
from monitor.draws import Draw


def make_draws(count, start_round=1):
    """정해진 규칙의 가짜 회차: 6개 고유 번호, 7일 간격, 보너스는 본번호 밖."""
    rows = []
    for offset in range(count):
        round_no = start_round + offset
        numbers = sorted({((round_no * 7 + i * 7) % 45) + 1 for i in range(6)})
        bonus = next(n for n in range(1, 46) if n not in numbers)
        rows.append(Draw(round_no, (date(2002, 12, 7) + timedelta(days=7 * (round_no - 1))).isoformat(),
                         tuple(numbers), bonus))
    return tuple(rows)


HISTORY = make_draws(120)


def loader(rows):
    """`draws.history` 대신 쓰는 로더: 그 회차 직전까지의 가짜 회차를 돌려준다."""
    return lambda target: (tuple(d for d in rows if d.round <= target), {"ml_last_round": target})


def purchases(*rows):
    lines = ["purchased_at,round,status,slot,mode,numbers,ml_numbers"]
    lines += [",".join(row) for row in rows]
    return "\n".join(lines) + "\n"


def draws_csv(*rows):
    lines = ["round,draw_date,numbers,bonus,prize_1,prize_2,prize_3,prize_4,prize_5"]
    lines += [",".join(row) for row in rows]
    return "\n".join(lines) + "\n"


def numbers_text(numbers):
    return " ".join(f"{n:02d}" for n in numbers)


class Folder:
    """`records/` 폴더 하나를 만들고 정리한다."""

    def __init__(self, purchases_text="", draws_text=""):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        (self.path / "purchases.csv").write_text(purchases_text, encoding="utf-8")
        (self.path / "draws.csv").write_text(draws_text, encoding="utf-8")

    def __enter__(self):
        return self.path

    def __exit__(self, *args):
        self.temp.cleanup()


class PredictionTests(unittest.TestCase):
    def test_prediction_uses_only_the_rounds_before_it(self):
        seen = {}
        real_train = ml.train

        def spy(rows, training_end=None):
            seen["last"] = rows[-1].round
            return real_train(rows, training_end)

        with patch("monitor.ml_experiment.ml.train", side_effect=spy):
            entry = experiment.predict(HISTORY, 101)
        self.assertEqual(seen["last"], 100)
        self.assertEqual((entry["round"], entry["status"], entry["training_end"]), (101, "predicted", 100))
        self.assertEqual((len(entry["top10"]), len(entry["top20"])), (10, 20))
        self.assertEqual(len(set(entry["top10"])), 10)
        self.assertTrue(set(entry["top10"]) <= set(entry["top20"]))
        # 같은 자료로 직접 채점한 순위와 같아야 한다: 회차 101의 번호가 학습에 섞이지 않았다는 증거.
        expected = [number for number, _ in ml.score(HISTORY[:100])]
        self.assertEqual(entry["top20"], expected[:20])

    def test_a_short_history_is_refused(self):
        with self.assertRaises(ml.HistoryError):
            experiment.predict(HISTORY[:40], 41)


class SettleTests(unittest.TestCase):
    def entry(self, top10, top20=None):
        return {"round": 101, "status": "predicted", "top10": top10, "top20": top20 or top10}

    def test_hits_count_main_numbers_only(self):
        draw = {"round": 101, "draw_date": "2004-10-16", "numbers": [7, 10, 13, 20, 30, 41], "bonus": 21}
        entry = experiment.settle(self.entry([7, 13, 21, 22, 30], [7, 13, 21, 22, 30, 31, 32]), draw, [])
        self.assertEqual((entry["top10_hits"], entry["top20_hits"]), (3, 3))  # 보너스 21은 세지 않는다
        self.assertEqual((entry["status"], entry["draw_date"]), ("settled", "2004-10-16"))
        self.assertEqual(entry["purchases"]["games"], 0)

    def test_purchases_split_the_ml_part_and_the_auto_part(self):
        draw = {"round": 101, "draw_date": "2004-10-16", "numbers": [2, 5, 9, 11, 33, 44], "bonus": 7}
        games = [{"slot": "A", "mode": "반자동", "numbers": [2, 5, 9, 11, 20, 30], "ml_numbers": [2, 5, 9]},
                 {"slot": "A", "mode": "반자동", "numbers": [1, 22, 23, 31, 40, 45], "ml_numbers": [1, 22, 23]},
                 {"slot": "A", "mode": "자동", "numbers": [11, 33, 12, 13, 14, 15], "ml_numbers": []}]
        entry = experiment.settle(self.entry([1, 2, 3], [1, 2, 3]), draw, games)
        totals = entry["purchases"]
        self.assertEqual((totals["games"], totals["semi_games"], totals["auto_only_games"]), (3, 2, 1))
        self.assertEqual((totals["ml_picks"], totals["ml_hits"]), (6, 3))  # 2,5,9는 셋 다 적중
        self.assertEqual((totals["auto_picks"], totals["auto_hits"]), (6, 1))  # 11 한 개만
        self.assertEqual([row["ml_hits"] for row in entry["games"]], [3, 0, 0])
        self.assertEqual([row["auto_hits"] for row in entry["games"]], [1, 0, 2])

    def test_a_반자동_game_recorded_before_ml_numbers_is_counted_apart(self):
        draw = {"round": 101, "draw_date": "2004-10-16", "numbers": [1, 2, 3, 4, 5, 6], "bonus": 45}
        entry = experiment.settle(self.entry([1], [1]),
                                  draw, [{"slot": "A", "mode": "반자동", "numbers": [1, 2, 3, 4, 5, 6], "ml_numbers": []}])
        self.assertEqual((entry["purchases"]["unknown_picks"], entry["purchases"]["ml_picks"]), (1, 0))


class RefreshTests(unittest.TestCase):
    def test_the_pending_round_gets_a_prediction_once_and_then_stays(self):
        text = purchases(("2026-11-30T13:57:02+09:00", "101", "ok", "A", "반자동",
                          numbers_text((1, 2, 3, 4, 5, 6)), "01 02 03"))
        with Folder(text) as records:
            document, report = experiment.refresh(records, loader=loader(HISTORY))
            self.assertEqual((report["created"], report["settled"]), ([101], []))
            self.assertEqual(document["rounds"][0]["status"], "predicted")
            path = records / experiment.FILE_NAME
            first = path.read_text(encoding="utf-8")
            second_document, second = experiment.refresh(records, loader=loader(HISTORY))
            self.assertTrue(second["unchanged"])
            self.assertEqual(path.read_text(encoding="utf-8"), first)
            self.assertEqual(second_document["rounds"][0]["top10"], document["rounds"][0]["top10"])

    def test_a_drawn_round_is_settled_with_the_recorded_numbers(self):
        drawn = HISTORY[-1]
        text = purchases(("2026-11-23T08:55:00+09:00", str(drawn.round), "ok", "A", "반자동",
                          numbers_text(drawn.numbers), numbers_text(drawn.numbers[:3])))
        with Folder(text, draws_csv((str(drawn.round), drawn.date, numbers_text(drawn.numbers),
                                     f"{drawn.bonus}", "1", "2", "3", "50000", "5000"))) as records:
            document, report = experiment.refresh(records, loader=loader(HISTORY))
            entry = document["rounds"][0]
            self.assertEqual(entry["status"], "settled")
            self.assertEqual(entry["actual_numbers"], list(drawn.numbers))
            self.assertEqual((entry["top10_hits"], entry["top20_hits"]),
                             (len(set(entry["top10"]) & set(drawn.numbers)), len(set(entry["top20"]) & set(drawn.numbers))))
            self.assertEqual(entry["purchases"]["semi_games"], 1)
            self.assertEqual(experiment.summarize(document["rounds"])["settled_rounds"], 1)
            self.assertIn("ML 가상 예측", experiment.round_line(entry))

    def test_backfill_fills_the_recent_rounds_without_peeking(self):
        rounds = HISTORY[-5:]
        text = draws_csv(*[(str(d.round), d.date, numbers_text(d.numbers), f"{d.bonus}", "1", "2", "3", "50000", "5000")
                           for d in rounds])
        with Folder("", text) as records:
            document, report = experiment.refresh(records, loader=loader(HISTORY), backfill=5)
            self.assertEqual(report["backfilled"], [d.round for d in rounds])
            self.assertEqual([e["round"] for e in document["rounds"]], [d.round for d in rounds])
            for entry in document["rounds"]:
                self.assertEqual(entry["training_end"], entry["round"] - 1)
                self.assertLess(entry["training_end"], entry["round"])
            summary = document["summary"]
            self.assertEqual(summary["settled_rounds"], 5)
            self.assertEqual((summary["first_round"], summary["last_round"]), (rounds[0].round, rounds[-1].round))
            self.assertAlmostEqual(summary["top10_average"],
                                   sum(e["top10_hits"] for e in document["rounds"]) / 5, places=3)

    def test_backfill_reaches_rounds_missing_from_the_records_folder(self):
        # records/draws.csv에는 최근 두 회차만 있어도, 히스토리에서 5회차를 채워야 한다.
        rounds = HISTORY[-5:]
        text = draws_csv(*[(str(d.round), d.date, numbers_text(d.numbers), f"{d.bonus}", "1", "2", "3", "50000", "5000")
                           for d in rounds[-2:]])
        with Folder("", text) as records:
            document, report = experiment.refresh(records, loader=loader(HISTORY), backfill=5)
            self.assertEqual(report["backfilled"], [d.round for d in rounds])
            self.assertEqual([e["round"] for e in document["rounds"]], [d.round for d in rounds])

    def test_summary_compares_with_the_random_expectation(self):
        entries = [{"round": 100 + i, "status": "settled", "top10_hits": 2, "top20_hits": 3,
                    "purchases": {"games": 1, "semi_games": 1, "unknown_picks": 0, "auto_only_games": 0,
                                  "ml_picks": 3, "ml_hits": 1, "auto_picks": 3, "auto_hits": 0}} for i in range(10)]
        summary = experiment.summarize(entries)
        self.assertEqual((summary["top10_average"], summary["top20_average"]), (2.0, 3.0))
        self.assertEqual(summary["top10_delta"], round(2.0 - experiment.RANDOM_TOP10, 3))
        self.assertEqual((summary["ml_hit_rate"], summary["auto_hit_rate"]), (round(1 / 3, 4), 0.0))

    def test_an_empty_summary_has_no_division_by_zero(self):
        summary = experiment.summarize([])
        self.assertEqual((summary["settled_rounds"], summary["top10_average"], summary["ml_hit_rate"]), (0, 0.0, None))
        self.assertIn("아직 정산된 회차가 없습니다", experiment.format_summary(experiment.empty_document()))

    def test_broken_rows_are_skipped(self):
        text = purchases(("2026-11-30T13:57:02+09:00", "101", "ok", "A", "자동", "01 02 03", ""),
                         ("2026-11-30T13:58:02+09:00", "x", "ok", "A", "자동", "01 02 03 04 05 06", ""),
                         ("2026-11-30T13:59:02+09:00", "101", "rejected", "", "", ""))
        with Folder(text, "round,draw_date,numbers,bonus\n101,2026-11-28,01 02,3\n") as records:
            self.assertEqual(experiment.purchased(records), {})
            self.assertEqual(experiment.drawn(records), {})


class CommandTests(unittest.TestCase):
    def test_the_command_writes_the_file_and_prints_a_line(self):
        rounds = HISTORY[-3:]
        text = draws_csv(*[(str(d.round), d.date, numbers_text(d.numbers), f"{d.bonus}", "1", "2", "3", "50000", "5000")
                           for d in rounds])
        with Folder("", text) as records:
            with patch("monitor.ml_experiment.load_history", loader(HISTORY)):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["ml-experiment", "--records", str(records), "--backfill", "3"]), 0)
            self.assertIn("🧪 ML 실험 일지", output.getvalue())
            document = json.loads((records / experiment.FILE_NAME).read_text(encoding="utf-8"))
            self.assertEqual(document["schema"], experiment.SCHEMA)
            self.assertEqual(len(document["rounds"]), 3)
            self.assertEqual(document["random_expectation"]["top10"], round(experiment.RANDOM_TOP10, 4))

    def test_the_json_flag_reports_what_changed(self):
        text = purchases(("2026-11-30T13:57:02+09:00", "101", "ok", "A", "반자동",
                          numbers_text((1, 2, 3, 4, 5, 6)), "01 02 03"))
        with Folder(text) as records:
            with patch("monitor.ml_experiment.load_history", loader(HISTORY)):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["ml-experiment", "--records", str(records), "--json"]), 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report["created"], [101])
            self.assertEqual(report["summary"]["settled_rounds"], 0)

    def test_the_winning_check_line_appears_only_for_a_settled_round(self):
        drawn = HISTORY[-1]
        text = purchases(("2026-11-23T08:55:00+09:00", str(drawn.round), "ok", "A", "자동",
                          numbers_text(drawn.numbers), ""))
        with Folder(text, draws_csv((str(drawn.round), drawn.date, numbers_text(drawn.numbers),
                                     f"{drawn.bonus}", "1", "2", "3", "50000", "5000"))) as records:
            with patch("monitor.ml_experiment.load_history", loader(HISTORY)):
                line = experiment_line(records, drawn.round)
            entry = experiment.load(records / experiment.FILE_NAME)["rounds"][0]
            self.assertEqual(entry["round"], drawn.round)
            self.assertIn(f"Top 10 **{entry['top10_hits']}/10**", line)
            self.assertIn("무작위 기대", line)
            self.assertEqual(experiment_line(records, 999), "")

    def test_stats_updates_the_experiment_file(self):
        text = purchases(("2026-11-30T13:57:02+09:00", "101", "ok", "A", "반자동",
                          numbers_text((1, 2, 3, 4, 5, 6)), "01 02 03"))
        with Folder(text) as records:
            with patch("monitor.ml_experiment.load_history", loader(HISTORY)):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["stats", "--records", str(records)]), 0)
            self.assertTrue((records / experiment.FILE_NAME).exists())


if __name__ == "__main__":
    unittest.main()
