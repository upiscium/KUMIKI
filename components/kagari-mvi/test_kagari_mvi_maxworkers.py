"""#602: MAX_WORKERS must be 1..9, because the WORKERS check is a one-digit character class."""
import importlib
import unittest

import kagari_mvi_consts as consts
import kagari_mvi_service as service


class MaxWorkersGuardTest(unittest.TestCase):
    def setUp(self):
        self.original = consts.MAX_WORKERS

    def tearDown(self):
        consts.MAX_WORKERS = self.original
        importlib.reload(service)

    def load(self, value):
        consts.MAX_WORKERS = value
        return importlib.reload(service)

    def test_ten_stops_loading_with_a_reason(self):
        with self.assertRaises(ValueError) as caught:
            self.load(10)
        self.assertIn("9", str(caught.exception))
        self.assertIn("9 以下", str(caught.exception))

    def test_zero_negative_and_non_integers_stop_loading(self):
        for value in (0, -1, 16, 8.0, "8", None, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.load(value)

    def test_one_to_nine_load_and_workers_of_matches(self):
        for top in range(1, 10):
            with self.subTest(max_workers=top):
                mod = self.load(top)
                for n in range(1, top + 1):
                    self.assertEqual(mod.workers_of(["a/x", "alice", str(n)]), n)
                for bad in (top + 1, 10):
                    self.assertEqual(mod.workers_of(["a/x", "alice", str(bad)]), 0)
                self.assertIn("[1-%d])" % top, mod.loop("cmd", "/t"))


if __name__ == "__main__":
    unittest.main()
