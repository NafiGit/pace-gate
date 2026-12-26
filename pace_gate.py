#!/usr/bin/env python3
"""pace-gate: check a work plan against a model release waiting-period policy.

Exit codes: 0 ALLOWED, 2 BLOCKED, 1 bad input or bad command line.
"""

import argparse
import json
import re
import sys
from datetime import date, timedelta
from decimal import Decimal

EXIT_ALLOWED = 0
EXIT_BAD_INPUT = 1
EXIT_BLOCKED = 2

CATEGORIES = ("capabilities", "safety", "other")
REQUIRED_FIELDS = ("model", "training_finished", "waiting_days", "work_items")
OPTIONAL_FIELDS = ("today", "max_capabilities_share_percent")
ITEM_FIELDS = ("name", "category", "compute_share_percent")
MAX_DECIMAL_PLACES = 6


class InputError(ValueError):
    """The config is missing, malformed or inconsistent."""


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"duplicate key {key!r} in JSON object")
        result[key] = value
    return result


def _reject_constant(value):
    raise InputError(f"{value} is not a valid number")


def load_config(path):
    """Read a JSON config. Fractions are kept as Decimal so sums are exact."""
    try:
        with open(path, encoding="utf-8-sig") as handle:
            return json.load(
                handle,
                parse_float=Decimal,
                parse_constant=_reject_constant,
                object_pairs_hook=_unique_keys,
            )
    except InputError:
        raise
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc.strerror or exc}") from exc
    except UnicodeDecodeError as exc:
        raise InputError(f"{path} is not valid UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise InputError(
            f"{path} is not valid JSON: {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})"
        ) from exc
    except (ValueError, ArithmeticError, RecursionError) as exc:
        raise InputError(f"{path} could not be parsed: {exc}") from exc


def _check_fields(obj, required, optional, where):
    if not isinstance(obj, dict):
        raise InputError(f"{where} must be a JSON object")
    missing = [key for key in required if key not in obj]
    if missing:
        raise InputError(f"{where} is missing required field(s): {', '.join(missing)}")
    # A misspelled optional field would silently drop a limit, so reject it.
    unknown = sorted(set(obj) - set(required) - set(optional))
    if unknown:
        names = ", ".join(repr(key) for key in unknown)
        raise InputError(f"{where} has unknown field(s): {names}")


def _text(value, where):
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{where} must be a non-empty string")
    # Newlines or escape codes could forge lines in the printed report.
    if not value.isprintable():
        raise InputError(f"{where} must not contain control characters")
    return value


def _date(value, where):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise InputError(f"{where} must be a real date as YYYY-MM-DD, got {value!r}")


def _percent(value, where):
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise InputError(f"{where} must be a number")
    if not 0 <= value <= 100:
        raise InputError(f"{where} must be between 0 and 100")
    number = Decimal(value)
    if number.as_tuple().exponent < -MAX_DECIMAL_PLACES:
        raise InputError(
            f"{where} must have at most {MAX_DECIMAL_PLACES} decimal places"
        )
    return number


def evaluate(config, default_today=None):
    """Validate a parsed config and return the verdict as a dict.

    Percentages in the result are Decimal values.
    """
    _check_fields(config, REQUIRED_FIELDS, OPTIONAL_FIELDS, "config")

    model = _text(config["model"], "model")
    finished = _date(config["training_finished"], "training_finished")
    if "today" in config:
        today = _date(config["today"], "today")
    else:
        today = default_today or date.today()

    waiting_days = config["waiting_days"]
    if type(waiting_days) is not int or waiting_days < 0:
        raise InputError("waiting_days must be a whole number, 0 or more")

    days_elapsed = (today - finished).days
    if days_elapsed < 0:
        raise InputError(f"training_finished ({finished}) is after today ({today})")
    try:
        ends_on = finished + timedelta(days=waiting_days)
    except OverflowError as exc:
        raise InputError("waiting_days is too large") from exc

    cap = None
    if "max_capabilities_share_percent" in config:
        cap = _percent(
            config["max_capabilities_share_percent"],
            "max_capabilities_share_percent",
        )

    work_items = config["work_items"]
    if not isinstance(work_items, list):
        raise InputError("work_items must be a list")

    totals = {category: Decimal(0) for category in CATEGORIES}
    items = []
    for index, raw in enumerate(work_items):
        where = f"work_items[{index}]"
        _check_fields(raw, ITEM_FIELDS, (), where)
        name = _text(raw["name"], f"{where}.name")
        category = raw["category"]
        if category not in CATEGORIES:
            raise InputError(
                f"{where}.category must be one of {', '.join(CATEGORIES)}, "
                f"got {category!r}"
            )
        share = _percent(
            raw["compute_share_percent"], f"{where}.compute_share_percent"
        )
        totals[category] += share
        items.append(
            {"name": name, "category": category, "compute_share_percent": share}
        )

    total = sum(totals.values())
    if total > 100:
        raise InputError(
            f"compute_share_percent adds up to {_fmt(total)}, more than 100"
        )

    active = days_elapsed < waiting_days
    reasons = []
    if active:
        blocked_names = [
            item["name"]
            for item in items
            if item["category"] == "capabilities" and item["compute_share_percent"] > 0
        ]
        if blocked_names:
            reasons.append(
                "waiting period is active and capabilities work is planned: "
                + ", ".join(blocked_names)
            )
    if cap is not None and totals["capabilities"] > cap:
        reasons.append(
            f"capabilities share {_fmt(totals['capabilities'])}% exceeds "
            f"the maximum of {_fmt(cap)}%"
        )

    return {
        "verdict": "BLOCKED" if reasons else "ALLOWED",
        "reasons": reasons,
        "model": model,
        "training_finished": finished.isoformat(),
        "today": today.isoformat(),
        "waiting_days": waiting_days,
        "days_elapsed": days_elapsed,
        "days_remaining": max(waiting_days - days_elapsed, 0),
        "waiting_period_ends": ends_on.isoformat(),
        "waiting_period_active": active,
        "max_capabilities_share_percent": cap,
        "compute_share_by_category": totals,
        "work_items": items,
    }


def _fmt(number):
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_report(result):
    if result["waiting_period_active"]:
        status = (
            f"ACTIVE, {result['days_remaining']} day(s) left, "
            f"ends {result['waiting_period_ends']}"
        )
    else:
        status = f"over since {result['waiting_period_ends']}"
    cap = result["max_capabilities_share_percent"]
    lines = [
        f"pace-gate: {result['verdict']}",
        "",
        f"Model:             {result['model']}",
        f"Training finished: {result['training_finished']}",
        f"Today:             {result['today']}",
        f"Days elapsed:      {result['days_elapsed']}",
        f"Required wait:     {result['waiting_days']} day(s)",
        f"Waiting period:    {status}",
        f"Capabilities cap:  {'not set' if cap is None else _fmt(cap) + '%'}",
        "",
        "Compute share by category:",
    ]
    for category, share in result["compute_share_by_category"].items():
        lines.append(f"  {category:<13}{_fmt(share):>10}%")
    lines += ["", "Work items:"]
    for item in result["work_items"]:
        lines.append(
            f"  [{item['category']}] {item['name']}: "
            f"{_fmt(item['compute_share_percent'])}%"
        )
    if not result["work_items"]:
        lines.append("  (none)")
    if result["reasons"]:
        lines += ["", "Blocked because:"]
        lines += [f"  - {reason}" for reason in result["reasons"]]
    return "\n".join(lines)


def _json_number(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"cannot serialise {type(value).__name__}")


class _Parser(argparse.ArgumentParser):
    # argparse exits with 2 on usage errors, which would read as BLOCKED.
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_BAD_INPUT, f"{self.prog}: error: {message}\n")


def main(argv=None):
    parser = _Parser(
        prog="pace_gate.py",
        description="Check a work plan against a model waiting-period policy.",
        epilog="exit codes: 0 ALLOWED, 2 BLOCKED, 1 bad input",
        allow_abbrev=False,
    )
    parser.add_argument("config", help="path to the JSON config")
    parser.add_argument("--json", action="store_true", help="print machine output")
    args = parser.parse_args(argv)

    try:
        result = evaluate(load_config(args.config))
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT

    if args.json:
        print(json.dumps(result, indent=2, default=_json_number))
    else:
        print(format_report(result))
    return EXIT_BLOCKED if result["verdict"] == "BLOCKED" else EXIT_ALLOWED


if __name__ == "__main__":
    sys.exit(main())
