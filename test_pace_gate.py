import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal

import pace_gate

HERE = os.path.dirname(os.path.abspath(__file__))


def item(category="safety", share=10, name="task"):
    return {"name": name, "category": category, "compute_share_percent": share}


def config(**overrides):
    base = {
        "model": "demo",
        "training_finished": "2026-03-01",
        "today": "2026-03-06",
        "waiting_days": 14,
        "work_items": [item()],
    }
    base.update(overrides)
    return base


def run(*args):
    """Run the CLI in process; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = pace_gate.main(list(args))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class VerdictTests(unittest.TestCase):
    def verdict(self, **overrides):
        return pace_gate.evaluate(config(**overrides))["verdict"]

    def test_capabilities_during_wait_is_blocked(self):
        work = [item("capabilities", Decimal("0.000001"))]
        self.assertEqual(self.verdict(work_items=work), "BLOCKED")

    def test_zero_share_capabilities_during_wait_is_allowed(self):
        self.assertEqual(self.verdict(work_items=[item("capabilities", 0)]), "ALLOWED")

    def test_safety_and_other_during_wait_are_allowed(self):
        work = [item("safety", 70), item("other", 30)]
        self.assertEqual(self.verdict(work_items=work), "ALLOWED")

    def test_wait_boundary(self):
        work = [item("capabilities", 5)]
        day13 = pace_gate.evaluate(config(today="2026-03-14", work_items=work))
        day14 = pace_gate.evaluate(config(today="2026-03-15", work_items=work))
        self.assertEqual((day13["verdict"], day13["days_remaining"]), ("BLOCKED", 1))
        self.assertEqual((day14["verdict"], day14["days_elapsed"]), ("ALLOWED", 14))
        self.assertFalse(day14["waiting_period_active"])

    def test_cap_applies_after_wait(self):
        verdict = self.verdict(
            today="2026-05-01",
            max_capabilities_share_percent=30,
            work_items=[item("capabilities", 20), item("capabilities", 11)],
        )
        self.assertEqual(verdict, "BLOCKED")

    def test_share_equal_to_cap_is_allowed_without_float_error(self):
        # As binary floats, 0.1 + 0.2 > 0.3.
        data = config(
            today="2026-05-01",
            max_capabilities_share_percent=0.3,
            work_items=[item("capabilities", 0.1), item("capabilities", 0.2)],
        )
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "c.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            self.assertEqual(run(path)[0], 0)

    def test_both_rules_give_two_reasons(self):
        result = pace_gate.evaluate(
            config(
                max_capabilities_share_percent=1,
                work_items=[item("capabilities", 5)],
            )
        )
        self.assertEqual(len(result["reasons"]), 2)

    def test_totals_by_category(self):
        work = [item("safety", 20), item("safety", 5), item("other", 1)]
        result = pace_gate.evaluate(config(work_items=work))
        self.assertEqual(
            result["compute_share_by_category"],
            {"capabilities": 0, "safety": 25, "other": 1},
        )

    def test_today_defaults_to_real_today(self):
        data = config()
        del data["today"]
        self.assertEqual(pace_gate.evaluate(data)["today"], date.today().isoformat())

    def test_empty_work_items_is_allowed(self):
        self.assertEqual(self.verdict(work_items=[]), "ALLOWED")


class ValidationTests(unittest.TestCase):
    def test_bad_configs_are_rejected(self):
        cases = {
            "not an object": [],
            "empty model": config(model=" "),
            "newline in model": config(model="a\nb"),
            "bad date": config(training_finished="2026-02-30"),
            "compact date": config(training_finished="20260301"),
            "null today": config(today=None),
            "future training": config(training_finished="2026-04-01"),
            "negative wait": config(waiting_days=-1),
            "float wait": config(waiting_days=Decimal("14.0")),
            "bool wait": config(waiting_days=True),
            "huge wait": config(waiting_days=10**12),
            "items not list": config(work_items={}),
            "item not object": config(work_items=["x"]),
            "bad category": config(work_items=[item("Capabilities")]),
            "negative share": config(work_items=[item(share=-1)]),
            "string share": config(work_items=[item(share="5")]),
            "too precise": config(work_items=[item(share=Decimal("1E-999999"))]),
            "total over 100": config(work_items=[item(share=60), item(share=41)]),
            "cap over 100": config(max_capabilities_share_percent=101),
            "misspelled cap": config(max_capability_share_percent=10),
            "unknown item key": config(work_items=[{**item(), "note": "x"}]),
        }
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(pace_gate.InputError):
                pace_gate.evaluate(data)

    def test_missing_field_is_named(self):
        data = config()
        del data["waiting_days"]
        with self.assertRaisesRegex(pace_gate.InputError, "waiting_days"):
            pace_gate.evaluate(data)

    def test_bad_files_exit_1_without_traceback(self):
        cases = {
            "broken": b"{",
            "nan": b'{"waiting_days": NaN}',
            "duplicate key": b'{"model": "a", "model": "b"}',
            "not utf-8": b"\xff\xfe\x00",
            "deeply nested": b"[" * 100000,
            "giant integer": b"1" * 10000,
        }
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "c.json")
            for label, content in cases.items():
                with open(path, "wb") as handle:
                    handle.write(content)
                with self.subTest(label):
                    code, out, err = run(path)
                    self.assertEqual((code, out), (1, ""))
                    self.assertTrue(err.startswith("error: "), err)


class CliTests(unittest.TestCase):
    blocked = os.path.join(HERE, "examples", "blocked.json")
    allowed = os.path.join(HERE, "examples", "allowed.json")

    def test_examples_and_exit_codes_as_a_real_process(self):
        script = os.path.join(HERE, "pace_gate.py")
        for args, expected in (
            ([self.allowed], 0),
            ([self.blocked], 2),
            (["no-such-file.json"], 1),
            ([], 1),
        ):
            with self.subTest(args=args):
                done = subprocess.run(
                    [sys.executable, script, *args], capture_output=True, text=True
                )
                self.assertEqual(done.returncode, expected, done.stderr)

    def test_usage_error_is_not_reported_as_blocked(self):
        self.assertEqual(run(self.allowed, "--bogus")[0], 1)

    def test_human_report(self):
        code, out, _ = run(self.blocked)
        self.assertEqual(code, 2)
        self.assertIn("pace-gate: BLOCKED", out)
        self.assertIn("coding benchmark push", out)

    def test_json_output(self):
        code, out, _ = run(self.blocked, "--json")
        data = json.loads(out)
        self.assertEqual(code, 2)
        self.assertEqual(data["verdict"], "BLOCKED")
        self.assertEqual(data["compute_share_by_category"]["capabilities"], 25)
        self.assertEqual(data["days_elapsed"], 5)


if __name__ == "__main__":
    unittest.main()
