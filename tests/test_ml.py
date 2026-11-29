"""The model port must stay identical to `lotto-lab`'s engine, and its sampling must behave."""

import json
import math
from pathlib import Path
import random
import unittest

from monitor import draws as draw_history
from monitor import ml


BUNDLED = json.loads(Path("monitor/data/draws.json").read_text(encoding="utf-8"))
# Recorded from `npm`-free node run of openhuman-apps codex/lotto-lab lotto-lab/dist/engine.js:
# generate(draws, {cutoff, method: 'ml', window: 100}).details / .ranking
REFERENCE = {
    1245: {
        "weights": [-0.00008175204960154085, -0.0019328801473776083, -0.003963818395158823,
                    -0.005705809080799295, 0.007218326039011455],
        "intercept": -1.8717983285115436,
        "rows": 53775, "start": 51, "end": 1245,
        "top": [5, 25, 4, 42, 32],
        "top_score": 0.13740173868923247,
    },
    1252: {
        "weights": [-0.000174886644879, -0.00139880421468, -0.00390476478622,
                    -0.00589052801153, 0.00723597663095],
        "intercept": -1.87179831102357,
        "rows": 54090, "start": 51, "end": 1252,
        "top": [44, 23, 33, 9, 19],
        "top_score": 0.1360907041274204,
    },
}


def rows_until(round_no):
    return [d for d in BUNDLED if d["round"] <= round_no]


def fresh_train(rows, end=None):
    """Train without the in-process model cache, so the comparison is real work."""
    ml._CACHE.clear()
    return ml.train(rows, end)


class ReferenceParityTests(unittest.TestCase):
    def test_training_matches_the_reference_engine(self):
        for cutoff, expected in REFERENCE.items():
            with self.subTest(cutoff=cutoff):
                model = fresh_train(rows_until(cutoff))
                self.assertEqual((model.training_rows, model.training_start_round, model.training_end_round),
                                 (expected["rows"], expected["start"], expected["end"]))
                for got, want in zip(model.weights, expected["weights"]):
                    self.assertAlmostEqual(got, want, places=12)
                self.assertAlmostEqual(model.intercept, expected["intercept"], places=12)

    def test_number_ranking_matches_the_reference_engine(self):
        for cutoff, expected in REFERENCE.items():
            with self.subTest(cutoff=cutoff):
                ranked = ml.score(rows_until(cutoff))
                self.assertEqual([number for number, _ in ranked][:5], expected["top"])
                self.assertEqual(len(ranked), 45)
                if expected["top_score"] is not None:
                    self.assertAlmostEqual(ranked[0][1], expected["top_score"], places=8)

    def test_scores_stay_in_a_narrow_band_around_the_base_rate(self):
        # The features carry almost no signal: every score sits within a couple of percent of 6/45.
        scores = [score for _, score in ml.score(rows_until(1252))]
        self.assertLess(max(scores) - min(scores), 0.01)
        self.assertTrue(all(abs(score - ml.BASE_RATE) < 0.01 for score in scores))

    def test_training_ignores_draws_after_the_training_end(self):
        past = rows_until(1245)
        changed = [dict(d) if d["round"] <= 1245 else {**d, "numbers": [1, 2, 3, 4, 5, 6], "bonus": 7}
                   for d in BUNDLED]
        self.assertEqual(fresh_train(past, 1245), fresh_train(changed, 1245))


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self.rows = ml.normalize(rows_until(1252))
        self.history = ml.History(self.rows)
        self.end = len(self.rows)

    def test_window_counts_match_a_direct_count(self):
        for window in ml.WINDOWS:
            for number in (1, 7, 45):
                with self.subTest(window=window, number=number):
                    direct = sum(1 for draw in self.rows[-window:] if number in draw.numbers)
                    self.assertEqual(self.history.count(self.end, number, window), direct)

    def test_gap_and_previous_hit_follow_the_last_draw(self):
        last = set(self.rows[-1].numbers)
        for number in range(1, 46):
            with self.subTest(number=number):
                self.assertEqual(self.history.previous_hit(self.end, number), 1 if number in last else 0)
        for number in last:
            self.assertEqual(self.history.gap(self.end, number), 0)

    def test_feature_vector_standardizes_like_the_reference(self):
        row = ml.features(self.history, self.end, 7)
        self.assertEqual(len(row), 5)
        size = min(100, self.end)
        count = self.history.count(self.end, 7, 100)
        self.assertAlmostEqual(row[1], (count / size - ml.BASE_RATE) / math.sqrt(ml.BASE_RATE * (1 - ml.BASE_RATE) / size))
        self.assertAlmostEqual(row[3], (min(self.history.gap(self.end, 7), 45) - 6.5) / 7.5)

    def test_history_rejects_gaps_duplicates_and_bad_numbers(self):
        rows = rows_until(10)
        with self.assertRaises(ml.HistoryError):
            ml.normalize([rows[0], rows[2]])
        with self.assertRaises(ml.HistoryError):
            ml.normalize([{**rows[1], "numbers": [1, 1, 2, 3, 4, 5]}])
        with self.assertRaises(ml.HistoryError):
            ml.normalize([{**rows[1], "numbers": [0, 1, 2, 3, 4, 5]}])
        with self.assertRaises(ml.HistoryError):
            ml.normalize([{**rows[1], "bonus": rows[1]["numbers"][0]}])

    def test_training_needs_enough_history(self):
        with self.assertRaises(ml.HistoryError):
            ml.train(rows_until(59))


class SamplingTests(unittest.TestCase):
    def setUp(self):
        self.ranked = ml.score(rows_until(1252))

    def test_pick_returns_sorted_unique_numbers_in_range(self):
        for _ in range(50):
            picked = ml.pick_weighted(self.ranked, 3, random.Random(7))
            self.assertEqual(len(picked), 3)
            self.assertEqual(list(picked), sorted(set(picked)))
            self.assertTrue(all(1 <= n <= 45 for n in picked))

    def test_pick_is_reproducible_for_a_seed_and_varies_across_games(self):
        self.assertEqual(ml.pick_weighted(self.ranked, 3, random.Random(3)),
                         ml.pick_weighted(self.ranked, 3, random.Random(3)))
        tickets = ml.pick_tickets(rows_until(1252), 5, 3, random.Random(11))
        self.assertEqual(len(tickets), 5)
        self.assertEqual(len(set(tickets)), 5)
        for ticket in tickets:
            self.assertEqual(len(set(ticket)), 3)

    def test_a_heavy_weight_dominates_the_draw(self):
        # 9:1 weights must land on the heavy number about nine times in ten.
        ranked = [(1, 9.0), (2, 1.0)]
        rng = random.Random(2024)
        hits = sum(1 for _ in range(4000) if ml.pick_weighted(ranked, 1, rng) == (1,))
        self.assertTrue(0.8 < hits / 4000 < 0.95, hits)

    def test_every_number_stays_reachable_under_the_real_scores(self):
        rng = random.Random(2024)
        counts = {number: 0 for number in range(1, 46)}
        for _ in range(2000):
            for number in ml.pick_weighted(self.ranked, 3, rng):
                counts[number] += 1
        self.assertTrue(all(counts.values()))

    def test_zero_or_negative_scores_still_draw(self):
        ranked = [(1, 0.0), (2, -1.0), (3, 0.5)]
        picked = ml.pick_weighted(ranked, 3, random.Random(5))
        self.assertEqual(picked, (1, 2, 3))

    def test_invalid_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            ml.pick_weighted(self.ranked, 0, random.Random(1))
        with self.assertRaises(ValueError):
            ml.pick_tickets(rows_until(1252), 6)


class BundledHistoryTests(unittest.TestCase):
    def test_bundle_covers_every_round_from_the_first_draw(self):
        rows = draw_history.load_bundled()
        self.assertEqual(rows[0].round, 1)
        self.assertEqual(rows[0].date, "2002-12-07")
        self.assertEqual(rows[0].numbers, (10, 23, 29, 33, 37, 40))
        self.assertEqual([draw.round for draw in rows], list(range(1, len(rows) + 1)))

    def test_bundle_keeps_the_reference_rounds_unchanged(self):
        # 1246회는 lotto-lab data.json의 마지막 회차와 같아야 한다 (16 22 23 24 27 28, 보너스 6).
        by_round = {draw.round: draw for draw in draw_history.load_bundled()}
        self.assertEqual(by_round[1246].numbers, (16, 22, 23, 24, 27, 28))
        self.assertEqual((by_round[1246].date, by_round[1246].bonus), ("2026-10-17", 6))
        self.assertEqual((by_round[1245].numbers, by_round[1245].bonus), ((4, 5, 25, 28, 32, 42), 12))
        self.assertGreaterEqual(len(by_round), 1252)


if __name__ == "__main__":
    unittest.main()
