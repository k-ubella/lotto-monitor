"""History loading: bundled rounds, the public-API backfill, and every way it may fail.

`history(target_round)` returns draws *up to and including* `target_round`, so the caller
that wants history for the round about to be drawn passes `target_round = on_sale_round - 1`.
"""

import json
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

from monitor import draws
from monitor.ml import HistoryError


BASE = date(2002, 12, 7)


def payload(round_no: int) -> dict:
    """A distinct, valid public-API payload for any round."""
    start = (round_no * 6) % 45
    numbers = sorted(((start + k) % 45) + 1 for k in range(6))
    bonus = next(n for n in range(1, 46) if n not in numbers)
    day = BASE + timedelta(days=7 * (round_no - 1))
    row = {"ltEpsd": round_no, "bnsWnNo": bonus, "ltRflYmd": day.strftime("%Y%m%d")}
    row.update({f"tm{i}WnNo": numbers[i - 1] for i in range(1, 7)})
    return {"resultCode": None, "data": {"list": [row]}}


class BundledTests(unittest.TestCase):
    def test_bundled_file_loads_as_contiguous_draws(self):
        rows = draws.load_bundled()
        self.assertEqual([draw.round for draw in rows], list(range(1, len(rows) + 1)))
        self.assertEqual(rows[-1].numbers, (9, 19, 23, 28, 33, 44))

    def test_missing_or_broken_file_is_a_history_error(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(HistoryError):
                draws.load_bundled(Path(folder) / "absent.json")
            path = Path(folder) / "draws.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(HistoryError):
                draws.load_bundled(path)


class ParseTests(unittest.TestCase):
    def test_public_payload_becomes_a_draw(self):
        draw = draws.parse_draw(payload(1253), 1253)
        self.assertEqual((draw.round, draw.date), (1253, "2026-12-05"))
        self.assertEqual(len(draw.numbers), 6)
        self.assertNotIn(draw.bonus, draw.numbers)

    def test_unexpected_payloads_are_rejected(self):
        for bad in [None, {}, {"data": {}}, {"data": {"list": []}}, {"data": {"list": [{"ltEpsd": 1254}]}}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                draws.parse_draw(bad, 1253)
        duplicate = payload(1253)
        duplicate["data"]["list"][0]["tm1WnNo"] = duplicate["data"]["list"][0]["tm6WnNo"]
        with self.assertRaises(ValueError):
            draws.parse_draw(duplicate, 1253)


class HistoryTests(unittest.TestCase):
    def test_history_stops_at_the_requested_round_without_calling_the_api(self):
        rows, detail = draws.history(1200, fetch=lambda round_no: self.fail("no fetch expected"))
        self.assertEqual((rows[-1].round, len(rows)), (1200, 1200))
        self.assertEqual((detail["ml_expected_round"], detail["ml_last_round"], detail["ml_backfill"]),
                         (1200, 1200, 0))
        self.assertEqual(detail["ml_source"], "bundled")

    def test_missing_rounds_are_filled_from_the_api_in_order(self):
        calls = []

        def fake_fetch(round_no):
            calls.append(round_no)
            return draws.parse_draw(payload(round_no), round_no)

        rows, detail = draws.history(1254, fetch=fake_fetch)
        self.assertEqual(calls, [1253, 1254])
        self.assertEqual((rows[-1].round, detail["ml_last_round"], detail["ml_backfill"]), (1254, 1254, 2))
        self.assertEqual(detail["ml_source"], "bundled+api")

    def test_a_failed_lookup_keeps_the_history_it_has(self):
        calls = []

        def failing(round_no):
            calls.append(round_no)
            raise OSError("blocked")

        rows, detail = draws.history(1256, fetch=failing)
        self.assertEqual(calls, [1253])
        self.assertEqual(rows[-1].round, 1252)
        self.assertEqual((detail["ml_backfill"], detail["ml_source"]), (0, "bundled_only"))

    def test_backfill_stops_at_its_limit(self):
        calls = []

        def fake_fetch(round_no):
            calls.append(round_no)
            return draws.parse_draw(payload(round_no), round_no)

        rows, detail = draws.history(1360, fetch=fake_fetch, max_backfill=3)
        self.assertEqual(calls, [1253, 1254, 1255])
        self.assertEqual((rows[-1].round, detail["ml_source"]), (1255, "bundled+api_partial"))

    def test_backfill_respects_the_time_budget(self):
        ticks = iter(range(100))

        def fake_fetch(round_no):
            return draws.parse_draw(payload(round_no), round_no)

        rows, detail = draws.history(1300, fetch=fake_fetch, budget=0.0, clock=lambda: next(ticks))
        self.assertEqual(rows[-1].round, 1252)
        self.assertEqual(detail["ml_backfill"], 0)

    def test_target_before_the_first_draw_is_a_history_error(self):
        with self.assertRaises(HistoryError):
            draws.history(0)

    def test_rounds_that_do_not_join_the_file_are_not_used(self):
        def wrong_round(round_no):
            return draws.parse_draw(payload(round_no + 5), round_no + 5)

        rows, detail = draws.history(1256, fetch=wrong_round)
        self.assertEqual(rows[-1].round, 1252)
        self.assertEqual((detail["ml_backfill"], detail["ml_source"]), (0, "bundled_only"))


if __name__ == "__main__":
    unittest.main()
