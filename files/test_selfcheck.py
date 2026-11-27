#!/usr/bin/env python3
"""Tests for selfcheck.py's own logic. Run: python3 ~/.claude/test_selfcheck.py

Uses a throwaway state file, activity log and setup folder and a fake fingerprint, so it touches nothing
real and starts no servers.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SELFCHECK_STATE"] = str(Path(tempfile.mkdtemp()) / "state.json")
os.environ["ACTIVITY_LOG"] = str(Path(tempfile.mkdtemp()) / "activity.log")
os.environ.pop("CLAUDE_CODE_SESSION_ATTENDED", None)
os.environ["CLAUDE_CODE_ENTRYPOINT"] = "cli"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import activity  # noqa: E402  (both must follow the environment setup above)
import selfcheck as sc  # noqa: E402

sc.fingerprint = lambda: "config-A"
sc.CLAUDE = Path(tempfile.mkdtemp())  # a plain folder: record() must never commit the real setup from a test


def frame(text):
    return f"Content-Length: {len(text)}\r\n\r\n{text}".encode()


def test_failing_connectors():
    listing = ("plugin:x:y: npx y - ✔ Connected\n"
               "waiting: https://h (HTTP) - ! Needs authentication\n"
               "bad: false  - ✘ Failed to connect — CONNECTION_CLOSED: Connection closed\n"
               "claude.ai Gmail: https://g - ✘ Failed to connect — timeout\n")
    assert sc.failing_connectors(listing) == ["bad", "claude.ai Gmail"]
    assert sc.failing_connectors("a: b - ✔ Connected\n") == []


def test_lsp_frames():
    one, two = frame('{"id":1}'), frame('{"id":2}')
    assert list(sc.lsp_frames(one + two)) == [{"id": 1}, {"id": 2}]
    assert list(sc.lsp_frames(one[:-3])) == []            # body not complete yet
    assert list(sc.lsp_frames(one + two[:-1])) == [{"id": 1}]
    assert list(sc.lsp_frames(b"log line\r\n\r\nmore")) == []  # not an LSP frame


def test_script_of():
    assert sc.script_of("/a/hook.sh") == (Path("/a/hook.sh"), True)
    assert sc.script_of("bash /a/hook.sh arg") == (Path("/a/hook.sh"), False)
    assert sc.script_of("/opt/bin/python3 /a/x.py stop-hook") == (Path("/a/x.py"), False)
    assert sc.script_of("/a/hook.sh > /tmp/out.log") == (Path("/a/hook.sh"), True)  # redirect target ignored
    assert sc.script_of("echo junk") is None
    assert sc.script_of("unbalanced 'quote") is None


def test_hook_waits_for_a_changed_config_to_settle():
    wait = sc.SETTLE
    sc.update_state(passed="config-old", nagged=None, pending=None)
    assert sc.due({}, now=1000) is None                    # a changed config, seen for the first time: start the clock
    assert sc.due({}, now=1000 + wait - 1) is None         # still settling: whoever is editing it is not done
    assert sc.due({}, now=1000 + wait) == "config-A"       # unchanged long enough: this turn end checks it
    assert sc.due({}, now=1001 + wait) is None             # taken: other turn ends leave it alone
    assert sc.due({}, now=1000 + 2 * wait) == "config-A"   # that run died without a verdict: tried again
    sc.update_state(nagged="config-A")
    assert sc.due({}, now=10 ** 9) is None                 # a failing config is said once
    sc.update_state(passed="config-A", nagged=None)
    assert sc.due({}, now=10 ** 9) is None                 # config matches the last pass
    sc.update_state(passed="config-old", pending={"config": "config-B", "since": 0})
    assert sc.due({}, now=10 ** 9) is None                 # the config changed again: the clock starts over
    sc.update_state(pending="damaged")
    assert sc.due({}, now=5) is None and sc.due({}, now=5 + wait) == "config-A"  # a damaged entry heals itself
    sc.update_state(pending={"config": "config-A", "since": 0})
    assert sc.due({"stop_hook_active": True}, now=10 ** 9) is None
    sc.STATE.unlink()
    assert sc.due({}, now=1) is None and sc.due({}, now=1 + wait) == "config-A"  # no state file yet


def test_hook_runs_the_check_itself_and_wakes_only_on_failure():
    real, due_now = sc.CHECKS, {"passed": "config-old", "nagged": None, "pending": {"config": "config-A", "since": 0}}
    try:
        sc.CHECKS = {"stand-in": lambda: []}
        sc.update_state(**due_now)
        assert sc.stop_hook({}) == []                      # due and passing: nobody is woken
        assert sc.read_json(sc.STATE)["passed"] == "config-A"
        sc.CHECKS = {"stand-in": lambda: ["a connector is down"]}
        sc.update_state(**due_now)
        assert sc.stop_hook({}) == ["a connector is down"]  # due and failing: this wakes the session
        assert sc.stop_hook({}) == []                      # said once
        sc.update_state(nagged=None, pending=None)
        assert sc.stop_hook({}) == []                      # seen for the first time: left to settle, nothing runs
    finally:
        sc.CHECKS = real


def test_hook_records_the_config_it_checked():
    real = sc.CHECKS

    def check_while_the_config_changes():
        sc.fingerprint = lambda: "config-B"                # the setup is edited while the checks run
        return []
    try:
        sc.CHECKS = {"stand-in": check_while_the_config_changes}
        sc.update_state(passed="config-old", nagged=None, pending={"config": "config-A", "since": 0})
        assert sc.stop_hook({}) == []
        assert sc.read_json(sc.STATE)["passed"] == "config-A"  # what was checked, not the edit made meanwhile
        assert sc.due({}, now=10 ** 9) is None             # the edit is new: its own clock starts
        assert sc.read_json(sc.STATE)["pending"]["config"] == "config-B"
    finally:
        sc.CHECKS, sc.fingerprint = real, lambda: "config-A"


def test_stop_hook_command_exit_codes():
    import contextlib
    import io
    real_hook, real_read = sc.stop_hook, sc.read_json
    sc.read_json = lambda path, default=None: {} if path == "/dev/stdin" else real_read(path, default)

    def raises(_payload):
        raise RuntimeError("boom")
    try:
        for stand_in, code in ((lambda _p: ["x is down"], 2), (lambda _p: [], 0), (raises, 0)):
            sc.stop_hook, said = stand_in, io.StringIO()
            with contextlib.redirect_stderr(said):
                assert sc.main(["stop-hook"]) == code      # 2 wakes the session; 0 never does, even on a crash
            assert said.getvalue() == ("" if code == 0 else sc.WAKE + "\n- x is down\n")
    finally:
        sc.stop_hook, sc.read_json = real_hook, real_read


def test_failed_weekly_run_rearms_the_hook():
    sc.update_state(passed="config-A", nagged="config-A", pending={"config": "config-A", "since": 0})
    sc.record(["something broke"], "weekly")
    assert sc.read_json(sc.STATE)["passed"] is None
    assert sc.due({}, now=10 ** 9) == "config-A"           # re-armed: the next attended turn end checks again
    sc.update_state(nagged="config-A")                     # ... and said it
    sc.record(["something broke"], "manual")               # a failing manual run does not re-arm
    assert sc.due({}, now=2 * 10 ** 9) is None
    sc.record([], "manual")
    assert sc.read_json(sc.STATE)["passed"] == "config-A"


def commits(repo):
    return int(sc.output_of(["git", "-C", str(repo), "rev-list", "--count", "--all"]).strip() or 0)


def test_passing_run_commits_the_setup():
    repo = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for key, value in (("user.name", "test"), ("user.email", "test@example.invalid")):  # no global identity needed
        subprocess.run(["git", "-C", str(repo), "config", key, value], check=True)
    (repo / "settings.json").write_text("{}")
    sc.commit_setup(repo)
    assert commits(repo) == 0                              # a repository this setup did not start is left alone
    (repo / ".gitignore").write_text(sc.HISTORY_MARK + "\n")
    assert sc.COMMITS is False                             # SELFCHECK_STATE is set: never the real history
    saved, sc.CLAUDE, sc.COMMITS = sc.CLAUDE, repo, True
    try:
        sc.record(["something broke"])
        assert commits(repo) == 0                          # a failing run is not a restore point
        sc.record([])
        assert commits(repo) == 1                          # a passing run is
        sc.record([], "hook")
        assert commits(repo) == 1                          # nothing changed: no empty commit
        (repo / "settings.json").write_text('{"edited": true}')
        sc.record([], "hook", config="config-before-the-edit")
        assert commits(repo) == 1                          # edited while the checks ran: not committed as good
    finally:
        sc.CLAUDE, sc.COMMITS = saved, False
    inner = repo / "inner"                                 # a plain folder inside a repository
    inner.mkdir()
    (inner / "new.txt").write_text("x")
    sc.commit_setup(inner)
    assert commits(repo) == 1                              # never commits into a parent repository
    sc.commit_setup(Path(tempfile.mkdtemp()))              # not a repository at all: nothing happens


def test_commit_that_times_out_leaves_no_lock():
    repo = Path(tempfile.mkdtemp())
    (repo / ".git").mkdir()
    (repo / ".gitignore").write_text(sc.HISTORY_MARK + "\n")
    (repo / ".git" / "index.lock").touch()                 # what a git killed mid-commit leaves behind

    def hangs(*_args, **_options):
        raise subprocess.TimeoutExpired("git", 30)
    real, sc.subprocess.run = sc.subprocess.run, hangs
    try:
        sc.commit_setup(repo)                              # must not raise
    finally:
        sc.subprocess.run = real
    assert not (repo / ".git" / "index.lock").exists()


def test_activity_log_and_summary():
    activity.LOG.write_text("not json\n" + json.dumps({"at": 0, "event": "tests_run", "project": "/x/old"}) + "\n")
    activity.note("tests_run", project="/x/proj", seconds=120, broken=False, failing=2, interrupted=True)
    activity.note("tests_run", project="/x/proj", seconds=60, broken=True, failing=2, interrupted=False)
    activity.note("selfcheck_blocked_turn")                # the old name for an interruption still counts
    activity.note("selfcheck_interrupted")
    sc.record(["connectors"])                              # logs one failed self-check run
    text = activity.summary(7)
    assert "Project tests: 2 runs, about 3 min" in text and "old" not in text  # the bad and the old line are skipped
    assert "proj: 2 runs, interrupted Claude 1 time, could not be run 1 time, 2 tests failing" in text
    assert "Self-check: 1 run, 1 failed; it interrupted a session 2 times" in text
    session = f"test{os.getpid()}"                         # the shell hook writes the same shape into the same log
    plan = {"session_id": session, "tool_input": {"file_path": "/x/docs/plan_t.md", "content": "x\n" * 30}}
    try:
        if sc.GOLDFISH.exists():                           # the plan-review hook is installed only with the EGM plugin
            sc.output_of([str(sc.GOLDFISH)], json.dumps(plan))
            assert "Plan reviews asked for: 1" in activity.summary(7)
    finally:
        for marker in Path(os.environ.get("TMPDIR") or "/tmp").glob(f"egm-nudge-{session}-*"):
            marker.unlink()
    activity.note("odd", value=object())                   # a value JSON cannot hold is written as text
    saved, activity.LOG = activity.LOG, Path(os.devnull) / "log"
    try:
        activity.note("lost")                              # a log that cannot be written is ignored
        assert activity.summary(7).startswith("Nothing recorded")
    finally:
        activity.LOG = saved
    assert "odd" in activity.LOG.read_text() and "lost" not in activity.LOG.read_text()


def test_plugin_hooks_that_cannot_start():
    root = Path(tempfile.mkdtemp())
    (root / "hooks").mkdir()
    (root / "scripts").mkdir()
    (root / "scripts" / "ok.sh").write_text("true")
    hooks = {"hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "definitely-not-installed-xyz", "args": ["hook"]}]}],
        "PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "definitely-not-installed-xyz", "args": ["x"]},
                                                     {"type": "command", "command": "sh ${CLAUDE_PLUGIN_ROOT}/scripts/ok.sh"}]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/gone.sh"},
                                    {"type": "command", "command": "FOO=1 node ${CLAUDE_PLUGIN_ROOT}/x.js"},
                                    {"type": "prompt", "prompt": "not a program"}]}]}}
    (root / "hooks" / "hooks.json").write_text(json.dumps(hooks))
    found = {(event, program) for event, program in sc.plugin_hook_programs(root)}
    assert ("Stop", "definitely-not-installed-xyz") in found and ("PostToolUse", "sh") in found
    assert ("SessionStart", f"{root}/scripts/gone.sh") in found and ("SessionStart", "node") in found
    missing = {program for _, program in found if sc.program_missing(program)}
    assert missing == {"definitely-not-installed-xyz", f"{root}/scripts/gone.sh"}, missing
    assert list(sc.plugin_hook_programs(Path(tempfile.mkdtemp()))) == []   # no hooks file: nothing


def test_unattended_sessions_never_run_the_check():
    sc.update_state(passed="config-old", nagged=None, pending={"config": "config-A", "since": 0})
    for name, value in (("CLAUDE_CODE_ENTRYPOINT", "sdk-cli"), ("CLAUDE_CODE_SESSION_ATTENDED", "0")):
        saved = os.environ.get(name)
        os.environ[name] = value
        try:
            assert sc.due({}, now=10 ** 9) is None
        finally:
            os.environ.pop(name) if saved is None else os.environ.__setitem__(name, saved)
    assert sc.due({}, now=10 ** 9) == "config-A"           # attended again: nothing was used up


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        test()
    print(f"test_selfcheck: {len(tests)} of {len(tests)} tests passed")
