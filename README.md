# pace-gate

## The problem

Some model release policies include a waiting period: for a set time after a
new frontier model finishes training (for example 14 days), it may be used for
safety work but not for capabilities research. A rule that lives only in a
document is easy to miss when work is being scheduled.

pace-gate turns the rule into a check. Give it a JSON file describing the model
and the planned work, and it answers `ALLOWED` or `BLOCKED` with an exit code
that a script or CI job can act on.

It checks the plan you declare. It does not observe what actually runs, and it
trusts the category you give each work item, so it supports human review rather
than replacing it.

One file, Python standard library only (written for 3.8 or later; tested on
3.12). No network access or credentials.

## Usage

Run from this directory:

```sh
python3 pace_gate.py examples/blocked.json
python3 pace_gate.py examples/allowed.json
python3 pace_gate.py examples/blocked.json --json
python3 -m unittest -v
```

Use it as a gate, so the next command runs only if the plan is allowed:

```sh
python3 pace_gate.py examples/allowed.json && echo "proceed"
```

**The files in `examples/` are demo data.** The model name, dates and work
items are made up. They set `today` so that their results never change.

## Config format

```json
{
  "model": "demo-frontier-model",
  "training_finished": "2026-03-01",
  "today": "2026-03-06",
  "waiting_days": 14,
  "max_capabilities_share_percent": 40,
  "work_items": [
    {"name": "red-team evaluations", "category": "safety", "compute_share_percent": 55},
    {"name": "coding benchmark push", "category": "capabilities", "compute_share_percent": 25}
  ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `model` | yes | Model name (non-empty string) |
| `training_finished` | yes | Date as `YYYY-MM-DD` |
| `waiting_days` | yes | Whole number, 0 or more |
| `work_items` | yes | List of work items (may be empty) |
| `today` | no | Date as `YYYY-MM-DD`; defaults to the machine's local date |
| `max_capabilities_share_percent` | no | 0 to 100 |

Each work item needs `name`, `category` (`capabilities`, `safety` or `other`)
and `compute_share_percent` (0 to 100).

In a real gate, leave `today` out. Anyone who can set it can move the plan past
the waiting period.

## Rules

- Days elapsed is `today - training_finished`. The waiting period is active
  while days elapsed is less than `waiting_days`. With 14 days and training
  finished on 1 March, 14 March is still inside the period and 15 March is the
  first day outside it.
- **BLOCKED** if the period is active and any `capabilities` item has a share
  above 0.
- **BLOCKED** if a maximum is set and the total capabilities share is above it.
  This applies during and after the waiting period. Equal to the maximum is
  allowed.
- Otherwise **ALLOWED**.

## Input checks

Input that could give a misleading answer is rejected: missing, unknown
(including misspelled) or duplicate fields, `training_finished` after `today`,
shares adding up to more than 100, more than 6 decimal places in a percentage,
and control characters in names.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | ALLOWED |
| 2 | BLOCKED |
| 1 | Bad input or bad command line; no verdict was reached |

Errors go to stderr as text, including with `--json`. `--help` exits 0 without
checking anything.

## Screenshots

Blocked example (demo data): capabilities work planned during the waiting period exits with code 2.

![pace-gate blocked example output](screenshots/blocked.png)

Allowed example (demo data): only safety and other work during the waiting period exits with code 0.

![pace-gate allowed example output](screenshots/allowed.png)
