#!/usr/bin/env python3
"""What the always-on checks did: one line per event, and a summary of the last days.

  activity.py [days]     summary of the last 7 (or the given number of) days

The test hook, the self-check and the plan-review hook call note() (the shell hook appends the same
shape with jq) each time they do something: a test run, a self-check run, a session the self-check
interrupted, a copy check, a review nudge. The log is ~/.claude/state/activity.log, one JSON object per line:
{"at": unix seconds, "event": name, ...}. ACTIVITY_LOG points it elsewhere, which the tests use.
"""
import json
import os
import sys
import time
from pathlib import Path

LOG = Path(os.environ.get("ACTIVITY_LOG") or Path.home() / ".claude" / "state" / "activity.log")


def note(event, **fields):
    """Append one event. Whatever goes wrong is ignored: the log must never break the hook that writes it."""
    # ponytail: the file only grows, about 150 bytes per event; cut it by hand if that ever matters
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a") as log:
            log.write(json.dumps({"at": int(time.time()), "event": event, **fields}, default=str) + "\n")
    except Exception:
        pass


def events(days):
    """The events of the last `days` days, oldest first. Lines that are not events are skipped."""
    since, found = time.time() - days * 86400, []
    try:
        lines = LOG.read_text(errors="replace").splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("at"), (int, float)) and event["at"] >= since:
            found.append(event)
    return found


def count(number, word):
    return f"{number} {word}{'' if number == 1 else 's'}"


def summary(days=7):
    """Plain sentences about what the checks did and how often they interrupted."""
    seen = events(days)
    runs = [e for e in seen if e.get("event") == "tests_run"]
    checks = [e for e in seen if e.get("event") == "selfcheck"]
    woken = sum(e.get("event") in ("selfcheck_interrupted", "selfcheck_blocked_turn") for e in seen)  # new and old name
    nudges = sum(e.get("event") == "plan_review_nudge" for e in seen)
    copy_runs = [e for e in seen if e.get("event") == "reuse_check" and not e.get("skipped")]
    if not (runs or checks or woken or nudges or copy_runs):
        return f"Nothing recorded in the last {count(days, 'day')}."
    lines = [f"Last {count(days, 'day')}"]
    if runs:
        minutes = round(sum(e.get("seconds", 0) for e in runs) / 60)
        lines.append(f"Project tests: {count(len(runs), 'run')}, about {minutes} min in total")
        for project in sorted({str(e.get("project")) for e in runs}):
            mine = [e for e in runs if str(e.get("project")) == project]
            interrupted, broken = sum(bool(e.get("interrupted")) for e in mine), sum(bool(e.get("broken")) for e in mine)
            parts = [count(len(mine), "run")]
            parts += [f"interrupted Claude {count(interrupted, 'time')}"] if interrupted else []
            parts += [f"could not be run {count(broken, 'time')}"] if broken else []
            parts += [f"{count(mine[-1]['failing'], 'test')} failing at the last run"] if mine[-1].get("failing") else []
            lines.append(f"  {Path(project).name}: {', '.join(parts)}")
    if checks or woken:
        failed = sum(bool(e.get("failed")) for e in checks)
        lines.append(f"Self-check: {count(len(checks), 'run')}, {failed} failed; it interrupted a session {count(woken, 'time')}")
    if copy_runs:
        flagged = sum(e.get("copies", 0) for e in copy_runs)
        lines.append(f"Copy check: {count(len(copy_runs), 'run')}, {count(flagged, 'copied block')} flagged")
    if nudges:
        lines.append(f"Plan reviews asked for: {nudges}")
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        print(summary(int(sys.argv[1]) if len(sys.argv) > 1 else 7))
    except ValueError:  # the argument was not a number of days
        sys.exit(__doc__)
