"""Selection: 반자동 parameters, 독립적인 게임별 추출, and the 자동 fallback."""

import json
import random
import unittest
from datetime import date, timedelta

from monitor import ml, selection
from monitor.ml import Draw


def small_history(round_no=100):
    """A valid history long enough to train on: rounds 1..round_no, one week apart."""
    start = date(2002, 12, 7)
    return tuple(Draw(n, (start + timedelta(days=7 * (n - 1))).isoformat(), (1, 2, 3, 4, 5, 6), 7)
                 for n in range(1, round_no + 1))


class SelectionTests(unittest.TestCase):
    def test_working_history_gives_one_semi_auto_ticket_per_game(self):
        chosen = selection.choose(1253, 2, 3, loader=lambda target: (small_history(), {"ml_rounds": 100}),
                                  rng=random.Random(1))
        self.assertEqual((chosen.mode, chosen.semi_count, len(chosen.tickets)), ("semi", 3, 2))
        for ticket in chosen.tickets:
            self.assertEqual(len(set(ticket)), 3)
            self.assertEqual(list(ticket), sorted(ticket))
        self.assertEqual(chosen.detail["selection_code"], "ml_ready")
        self.assertEqual(chosen.detail["ml_rounds"], 100)

    def test_games_are_independent_draws(self):
        chosen = selection.choose(1253, 5, 3, loader=lambda target: (small_history(), {}), rng=random.Random(4))
        # 독립 추출이므로 이론적으로 겹칠 수 있지만, 45개 중 3개 조합(14,190가지)이 모두 같을 수는 없다.
        self.assertGreaterEqual(len(set(chosen.tickets)), 4)
        self.assertEqual(len(set(chosen.tickets)), len({tuple(sorted(t)) for t in chosen.tickets}))

    def test_loader_receives_the_round_before_the_target(self):
        seen = []

        def loader(target):
            seen.append(target)
            return small_history(), {}

        selection.choose(1253, 1, loader=loader, rng=random.Random(1))
        self.assertEqual(seen, [1252])

    def test_any_failure_falls_back_to_auto_without_raising(self):
        cases = {
            "history_short": ml.HistoryError("history_short"),
            "selection_invalid": ValueError("boom"),
            "selection_unavailable": OSError("blocked"),
        }
        for code, error in cases.items():
            with self.subTest(code=code):
                def loader(target, error=error):
                    raise error

                chosen = selection.choose(1253, 1, loader=loader)
                self.assertEqual((chosen.mode, chosen.semi_count, chosen.tickets), ("auto", 0, ()))
                self.assertEqual(chosen.detail["selection_mode"], "auto")
                self.assertEqual(chosen.detail["selection_code"], "ml_fallback")
                self.assertEqual(chosen.detail["ml_error"], code)

    def test_fallback_never_carries_exception_text(self):
        def loader(target):
            raise OSError("1234567890 SECRET")

        chosen = selection.choose(1253, 1, loader=loader)
        self.assertNotIn("SECRET", json.dumps(chosen.detail, ensure_ascii=False))

    def test_zero_semi_count_means_auto_by_request(self):
        chosen = selection.choose(1253, 1, 0)
        self.assertEqual((chosen.mode, chosen.detail["selection_code"]), ("auto", "auto_requested"))

    def test_out_of_range_arguments_are_rejected(self):
        for count in (-1, 6):
            with self.subTest(count=count), self.assertRaises(ValueError):
                selection.choose(1253, 1, count, loader=lambda target: (small_history(), {}))

    def test_semi_count_is_configurable(self):
        for count in (1, 2, 4, 5):
            with self.subTest(count=count):
                chosen = selection.choose(1253, 1, count, loader=lambda target: (small_history(), {}),
                                          rng=random.Random(9))
                self.assertEqual(len(chosen.tickets[0]), count)


class ParamTests(unittest.TestCase):
    def test_semi_auto_uses_gen_type_2_with_plain_comma_separated_numbers(self):
        chosen = selection.Selection("semi", 3, ((3, 7, 11),))
        self.assertEqual(selection.game_params(1, chosen),
                         [{"genType": "2", "arrGameChoiceNum": "3,7,11", "alpabet": "A"}])
        # Zero padding is not used: genType "1" clients send plain integers, and 반자동 uses the
        # same field (checked against roeniss/dhlottery-api, PyPI `dhapi`).
        self.assertNotIn("03", json.dumps(selection.game_params(1, chosen)))

    def test_every_game_gets_its_own_slot_and_numbers(self):
        chosen = selection.Selection("semi", 3, ((3, 7, 11), (2, 9, 40)))
        params = selection.game_params(2, chosen)
        self.assertEqual([entry["alpabet"] for entry in params], ["A", "B"])
        self.assertEqual([entry["arrGameChoiceNum"] for entry in params], ["3,7,11", "2,9,40"])

    def test_auto_and_missing_selection_send_gen_type_0_with_null(self):
        expected = [{"genType": "0", "arrGameChoiceNum": None, "alpabet": "A"},
                    {"genType": "0", "arrGameChoiceNum": None, "alpabet": "B"}]
        self.assertEqual(selection.game_params(2, selection.Selection("auto", 0)), expected)
        self.assertEqual(selection.game_params(2, None), expected)

    def test_param_json_round_trips(self):
        chosen = selection.Selection("semi", 3, ((1, 2, 3),))
        self.assertEqual(json.loads(json.dumps(selection.game_params(1, chosen)))[0]["genType"], "2")


if __name__ == "__main__":
    unittest.main()
