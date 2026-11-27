#!/usr/bin/env python3
"""Global Stop hook: run a registered project's tests when its code changed; interrupt on NEW failures.

  tests_on_change.py              as a Stop hook, with the payload on stdin
  tests_on_change.py --selftest   check this script's own logic

Projects are registered in ~/.claude/tests_on_change.json, keyed by repository so every checkout
and worktree of a project is covered (or by absolute folder path for a project without a remote):

  {"github.com/owner/repo": {
      "watch": ["src", "tests"],                 folder(s) whose code changes trigger a run
      "command": ["pytest", "-q"],               the test command, run from the project root
      "extensions": [".py"],                     optional; file types that count as code
      "failed": "^(?:FAILED|ERROR) (\\S+)",      optional; one group naming a failing test per line
      "network": false                           optional; true lets the tests reach the network
  }}

Tests run with the network denied unless "network" is exactly true: no outside connections, no name
lookups, no unix sockets. Localhost stays open because some suites start local servers, so a service
listening on this machine (a local broker or gateway) is still reachable. `ps` is the one program let
out of the sandbox: the sandbox refuses to start it, and suites read the process table.

Tests already failing on the first run are the baseline: they are named once, as information, and
never interrupt again. Each newly failing test interrupts once, after failing twice in a row (so a
flaky test cannot), and is then remembered until it passes again. A test run that cannot work is
reported once. Every real run leaves one line in the activity log (activity.py, in this folder).

Wire it with "asyncRewake": true so the run happens in the background: it exits 2 with the message
on stderr, which wakes Claude. A crash here never blocks a session; it is appended to
~/.claude/state/hook-errors.log.
"""
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

try:
    from activity import note
except Exception:  # the log is optional: a missing or broken activity.py must never stop this hook
    def note(*_args, **_fields):
        pass

CLAUDE = Path.home() / ".claude"
REGISTRY = CLAUDE / "tests_on_change.json"
STATE_DIR = CLAUDE / "state"
TEST_TIMEOUT = 900
SHOWN = 8  # failing tests named in the message; the rest are counted
SKIPPED_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".tox", "build", "dist", ".next", ".claude"}
PYTEST_FAILED = r"^(?:FAILED|ERROR) (\S+)"
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# macOS sandbox profile: everything allowed except the network; localhost still works, unix sockets do not.
# Keep the three localhost rules narrow (bind, inbound, outbound). A broad `(allow network* (local ip ...))`
# silently re-opens all outbound traffic, and allowing unix sockets re-opens name lookups (the resolver is
# reached through one). The selftest probes each of these; change the profile only with those probes passing.
# /bin/ps alone runs outside the sandbox: it is setuid, a sandboxed process may not start a setuid program,
# and suites read the process table. Other setuid programs (sudo and the like) are still refused.
OFFLINE = ('(version 1)(allow default)(deny network*)'
           '(allow network-bind (local ip "localhost:*"))(allow network-inbound (local ip "localhost:*"))'
           '(allow network-outbound (remote ip "localhost:*"))'
           '(allow process-exec (literal "/bin/ps") (with no-sandbox))')
TOOL_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"  # hooks may start with a bare PATH


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def checkout_of(folder):
    """(root, origin url) of the git checkout or worktree containing `folder`, or None.

    Reads the git files directly: this runs at every turn end in every project, and starting git costs more
    than the rest of the hook.
    """
    for root in (folder, *folder.parents):
        git_dir = root / ".git"
        if git_dir.is_file():  # a worktree: .git is a pointer file, and the shared config sits in its commondir
            git_dir = (root / git_dir.read_text().partition("gitdir:")[2].strip()).resolve()
            common = git_dir / "commondir"
            if common.is_file():
                git_dir = (git_dir / common.read_text().strip()).resolve()
        elif not git_dir.is_dir():
            continue
        try:
            origin = re.search(r'\[remote "origin"\][^\[]*?\burl\s*=\s*(\S+)', (git_dir / "config").read_text())
        except OSError:
            origin = None
        return root, origin.group(1) if origin else ""
    return None


def repo_key(url):
    """'git@github.com:Owner/Repo.git' and 'https://github.com/owner/repo' both give 'github.com/owner/repo'."""
    key = re.sub(r"^(\w+://)?([^@/]+@)?", "", url.strip()).replace(":", "/", 1)
    return re.sub(r"\.git$", "", key).rstrip("/").lower()


def registered(folder, registry):
    """Find the registry entry for the project that `folder` is in. Return (project root, entry) or None."""
    checkout = checkout_of(folder)
    if checkout and checkout[1] and repo_key(checkout[1]) in registry:
        return checkout[0], registry[repo_key(checkout[1])]
    for root in (folder, *folder.parents):  # no remote: match the folder or an ancestor by path
        if str(root) in registry:
            return root, registry[str(root)]
    return None


def watched(root, entry):
    """The existing folders this project watches. `watch` may be one folder or a list."""
    watch = entry["watch"]
    return [root / name for name in ([watch] if isinstance(watch, str) else watch) if (root / name).is_dir()]


def snapshot(folders, extensions):
    """Fingerprint of every code file under the folders: changes whenever code is edited, added or removed."""
    listing = []
    for top in folders:
        for folder, subfolders, names in os.walk(top):
            subfolders[:] = sorted(d for d in subfolders if d not in SKIPPED_DIRS)  # prune: never descend into these
            for name in sorted(n for n in names if n.endswith(tuple(extensions))):
                path = os.path.join(folder, name)
                try:
                    stat = os.stat(path)
                except OSError:  # deleted mid-walk, or a broken link
                    continue
                listing.append((path, stat.st_mtime_ns, stat.st_size))
    return hashlib.sha256(json.dumps(listing).encode()).hexdigest()[:16]


def failed_tests(output, pattern=PYTEST_FAILED):
    """Names of the failing tests in a test run's output: the pattern's group, once per matching line."""
    return {name.strip() for name in re.findall(pattern, ANSI.sub("", output), re.M)}


def run_tests(entry, root, timeout=TEST_TIMEOUT):
    """Run the project's test command. Return (output, exit code); -1 when it could not start or timed out."""
    sandboxed = entry.get("network") is not True  # only the JSON value true opens the network, never a typo
    command = ["/usr/bin/sandbox-exec", "-p", OFFLINE, *entry["command"]] if sandboxed else entry["command"]
    environment = {**os.environ, "PATH": f"{TOOL_PATH}:{os.environ.get('PATH', '')}"}
    try:
        process = subprocess.Popen(command, cwd=root, env=environment, text=True, start_new_session=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError as error:
        return repr(error), -1
    try:
        return process.communicate(timeout=timeout)[0], process.returncode
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)  # the whole group: the runner's own children would live on
        process.communicate()
        return f"timed out after {timeout}s", -1


def unattended():
    """Headless and SDK runs have nobody to read an interruption. Same rule as selfcheck.py."""
    return (os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk-")
            or os.environ.get("CLAUDE_CODE_SESSION_ATTENDED") in ("0", "false"))


def save(state_file, state):
    """Written whole then renamed, so another session never reads half a file and rebaselines.

    The temporary file is this process's own: sessions end turns at the same time.
    """
    state_file.parent.mkdir(parents=True, exist_ok=True)
    partial = state_file.with_suffix(f".{os.getpid()}.tmp")
    partial.write_text(json.dumps(state, indent=1) + "\n")
    os.replace(partial, state_file)


def log_crash(script):
    """Append the current exception to the crash log that the self-check reads. Shared by the background hooks.

    Stops growing past 200 KB, so a hook that fails the same way at every turn end cannot fill the disk.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    crashes = STATE_DIR / "hook-errors.log"
    if not crashes.exists() or crashes.stat().st_size < 200_000:
        with open(crashes, "a") as log:
            log.write(f"{script} {time.strftime('%F %T')}\n{traceback.format_exc()}\n")


def claim(lock):
    """Take the per-project lock so two turn ends never run the same suite at once. False if it is held."""
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except FileNotFoundError:
                continue  # released between the two calls: try again
            if age < TEST_TIMEOUT * 2 + 60:
                return False
            lock.unlink(missing_ok=True)  # left behind by a run that died: take over
    return False


def verdict(root, entry):
    """Run the project's tests if its code changed since the last run. Return a message for Claude, or None."""
    folders = watched(root, entry)
    if not folders:
        return None
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_file = STATE_DIR / f"tests-{hashlib.sha256(str(root).encode()).hexdigest()[:12]}.json"
    extensions, lock = entry.get("extensions", [".py"]), state_file.with_suffix(".lock")
    if snapshot(folders, extensions) == (read_json(state_file) or {}).get("tested") or not claim(lock):
        return None
    try:  # read again now the lock is held: another turn end may have just tested this very code
        state, current = read_json(state_file) or {}, snapshot(folders, extensions)
        if current == state.get("tested"):
            return None
        started = time.time()
        message = judge(root, entry, state, current, state_file)  # also fills in `state`
        note("tests_run", project=str(root), seconds=round(time.time() - started), broken=state.get("broken", False),
             failing=len(state.get("known_failures", [])), interrupted=bool(message))
        return message
    finally:
        lock.unlink(missing_ok=True)


def judge(root, entry, state, current, state_file):
    """Run the tests, update what is remembered about this checkout, and word the message."""
    pattern, rerun = entry.get("failed", PYTEST_FAILED), " ".join(entry["command"])
    output, exit_code = run_tests(entry, root)
    failures = failed_tests(output, pattern)
    state.update(tested=current, project=str(root))

    # Exit 0 means passed and 1 means some tests failed. Anything else did not really run. So did a
    # failing exit with no test name readable from the output: trusting that would hide every failure.
    if exit_code not in (0, 1) or (exit_code == 1 and not failures):
        already_reported, state["broken"] = state.get("broken", False), True
        save(state_file, state)  # known_failures untouched, so the baseline survives a broken run
        if already_reported:
            return None
        last_line = (ANSI.sub("", output).strip().splitlines() or ["no output"])[-1][:200]
        return (f"This project's tests could not be run or read (exit {exit_code}): {last_line}. "
                f"Check `{rerun}` and its entry in ~/.claude/tests_on_change.json, then finish.")

    new, first_run = set(), "known_failures" not in state
    if first_run:
        state["known_failures"] = sorted(failures)  # first good run: everything failing now is the baseline
    else:
        still_failing = set(state["known_failures"]) & failures
        new = failures - still_failing
        if new:  # keep only what fails twice in a row, so a flaky test cannot interrupt
            new &= failed_tests(run_tests(entry, root)[0], pattern)
        state["known_failures"] = sorted(still_failing | new)  # reported once, remembered until it passes
    state["broken"] = False
    save(state_file, state)
    names = sorted(failures if first_run else new)
    if not names:
        return None
    named = ", ".join(names[:SHOWN]) + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")
    if first_run:
        # Information, not a request to fix: these may be old failures in code this session never touched.
        # ponytail: said once per checkout, so each new worktree of a project with failing tests says it
        # again; remember it per project if that gets noisy.
        return (f"First test run recorded for this checkout: {len(names)} test(s) fail: {named}. They are now the "
                f"baseline and will not interrupt again. They may have been failing before this session, so do not "
                f"fix them unasked. Tell the user which tests fail, say so if your own change could have caused "
                f"any (rerun with `{rerun}`), then finish.")
    return (f"{len(names)} test(s) fail now that passed before this change: {named}. "
            f"Rerun with `{rerun}`, fix them or report them, then finish.")


def hook(payload, registry):
    """The decision for one turn end: a message that should interrupt Claude, or None."""
    if not registry or payload.get("stop_hook_active") or unattended():
        return None
    found = registered(Path(payload.get("cwd") or os.getcwd()), registry)
    return verdict(*found) if found else None


def selftest():
    """Drive the real logic with a fake test command that prints queued outputs, one per run."""
    global STATE_DIR
    root = Path(tempfile.mkdtemp()).resolve()
    STATE_DIR = root / "state"
    import activity  # not guarded here: a missing or broken activity.py fails the selftest, so the self-check says so
    activity.LOG = root / "activity.log"  # never the real log
    code, queue, fake = root / "src" / "a.py", root / "queue.json", root / "fake_runner.py"
    code.parent.mkdir()
    (root / "src" / "node_modules").mkdir()
    fake.write_text("import json, pathlib, sys\nq = pathlib.Path(sys.argv[1])\nouts = json.loads(q.read_text())\n"
                    "text, code = outs[0]\nprint(text)\nq.write_text(json.dumps(outs[1:] or outs))\nsys.exit(code)\n")
    entry = {"watch": "src", "network": True, "command": [sys.executable, str(fake), str(queue)]}
    old, new, flaky = "FAILED t::old - x\n", "FAILED t::new - y\n", "FAILED t::flaky - z\n"
    edits = iter(range(1, 100))

    def edit_code_then_run(*runs, entry=entry, file=code):
        """Change the code, queue what each test run prints as [text, exit code] or just text, then run."""
        file.write_text("x" * next(edits))
        queue.write_text(json.dumps([run if isinstance(run, list) else [run, 1] for run in runs]))
        return verdict(root, entry)

    assert failed_tests("FAILED t.py::a - boom\nERROR t.py::b\nPASSED t.py::c\n") == {"t.py::a", "t.py::b"}
    assert failed_tests("\x1b[31m FAIL \x1b[39m src/a.test.ts > adds\n ok b\n", r"^\s*FAIL\s+(.+)$") == {"src/a.test.ts > adds"}
    assert repo_key("git@github.com:Owner/Repo.git") == repo_key("https://github.com/owner/repo/") == "github.com/owner/repo"

    assert "could not be run" in (edit_code_then_run(["usage error", 4]) or "")  # broken before any baseline
    assert edit_code_then_run(["usage error", 4]) is None                         # still broken: reported once
    first = edit_code_then_run(old) or ""
    assert "t::old" in first and "do not fix them unasked" in first               # first good run: the baseline, named once
    queue.write_text(json.dumps([["", 0]]))
    assert judge(root, entry, {}, "any", STATE_DIR / "fresh.json") is None        # a first run with nothing failing is silent
    assert verdict(root, entry) is None                                           # no code change: tests do not run
    message = edit_code_then_run(old + new, old + new)
    assert message and "t::new" in message and "t::old" not in message            # only the new failure interrupts
    assert edit_code_then_run(old + new) is None                                  # already reported: not again
    assert edit_code_then_run(old + new + flaky, old + new) is None               # failed once, passed on rerun
    assert "could not be run" in (edit_code_then_run(["ERROR t/x.py - SyntaxError", 2]) or "")  # collection error
    assert edit_code_then_run(old + new) is None                                  # baseline survived the broken run
    assert "could not be run" in (edit_code_then_run(["3 tests failed, names unreadable", 1]) or "")
    assert edit_code_then_run(old) is None                                        # t::new fixed: forgotten
    assert "t::new" in (edit_code_then_run(old + new, old + new) or "")           # broken again: reported again
    many = "".join(f"FAILED t::n{i} - z\n" for i in range(SHOWN + 3))
    assert "and 3 more" in (edit_code_then_run(old + new + many, old + new + many) or "")
    assert edit_code_then_run(["", 0]) is None                                    # everything passes

    typed = {**entry, "extensions": [".ts"], "failed": r"^\s*FAIL\s+(.+)$", "watch": ["src", "missing"]}
    script = root / "src" / "b.ts"
    assert edit_code_then_run(["", 0], entry=typed, file=script) is None          # other file type: counted
    assert "b.test.ts > x" in (edit_code_then_run([" FAIL  b.test.ts > x", 1], [" FAIL  b.test.ts > x", 1],
                                                  entry=typed, file=script) or "")
    assert edit_code_then_run([" FAIL  b.test.ts > y", 1], entry=typed) is None   # a .py edit: not this entry's code

    before = snapshot([root / "src"], [".py"])
    (root / "src" / "node_modules" / "dep.py").write_text("ignored")
    assert snapshot([root / "src"], [".py"]) == before                            # pruned folders do not count
    assert verdict(root, {"watch": "missing", "command": ["true"]}) is None
    assert registered(root / "src", {str(root): entry}) == (root, entry)         # no remote: matched by ancestor path
    assert registered(root, {}) is None
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "remote", "add", "origin", "git@example.com:Me/Proj.git"], check=True)
    assert registered(root / "src", {"example.com/me/proj": entry}) == (root, entry)  # matched by repository
    worktree, pointer_target = root / "wt", root / ".git" / "worktrees" / "wt"    # a hand-made worktree
    (worktree / "src").mkdir(parents=True)
    pointer_target.mkdir(parents=True)
    (pointer_target / "commondir").write_text("../..\n")
    (worktree / ".git").write_text(f"gitdir: {pointer_target}\n")
    assert registered(worktree / "src", {"example.com/me/proj": entry}) == (worktree, entry)  # worktree: same repo

    # Offline by default. Each probe below is one way out; all must be shut, and localhost must stay open.
    probe = "import socket,sys; s=socket.socket(); s.settimeout(2); s.connect((sys.argv[1], 9)); "
    outside = {"command": [sys.executable, "-c", probe, "192.0.2.1"]}  # TEST-NET address: never a real host
    local = {"command": [sys.executable, "-c", probe, "127.0.0.1"]}
    lookup = {"command": [sys.executable, "-c", "import socket; socket.getaddrinfo('example.com', 443)"]}
    unix = {"command": [sys.executable, "-c", "import os, socket, tempfile\np = os.path.join(tempfile.mkdtemp(), 's')\n"
                        "a = socket.socket(socket.AF_UNIX); a.bind(p); a.listen(1)\nsocket.socket(socket.AF_UNIX).connect(p)"]}
    assert "not permitted" in run_tests(outside, root)[0]                         # no outside connection
    assert "gaierror" in run_tests(lookup, root)[0]                               # no name lookup
    assert "not permitted" in run_tests(unix, root)[0]                            # no unix socket to a local proxy
    assert "not permitted" in run_tests({**outside, "network": "true"}, root)[0]  # a typo does not open it
    assert "refused" in run_tests(local, root)[0]  # reached localhost; nothing listens on port 9
    assert len(run_tests({"command": ["ps", "-ax"]}, root)[0].splitlines()) > 1   # ps is let out: suites read the process table

    pid_file = root / "child.pid"   # a run that times out is killed together with the children it started
    slow = {"network": True, "command": ["sh", "-c", f"sleep 60 & echo $! > {pid_file}; wait"]}
    started = time.time()
    assert run_tests(slow, root, timeout=1)[1] == -1 and time.time() - started < 10
    time.sleep(0.3)
    try:
        os.kill(int(pid_file.read_text()), 0)
        raise AssertionError("the test command's child survived the timeout")
    except ProcessLookupError:
        pass

    code.write_text("changed again")
    queue.write_text(json.dumps([[old + new + "FAILED t::another - q\n", 1]]))
    registry, payload = {str(root): entry}, {"cwd": str(root / "src")}
    lock = next(STATE_DIR.glob("tests-*.json")).with_suffix(".lock")
    lock.touch()
    os.utime(lock, (0, 0))
    assert claim(lock)                                                            # a lock left by a dead run is taken over
    lock.touch()
    os.environ.pop("CLAUDE_CODE_SESSION_ATTENDED", None)
    os.environ["CLAUDE_CODE_ENTRYPOINT"] = "cli"
    assert hook(payload, registry) is None                                        # another run holds the lock
    lock.unlink()
    os.environ["CLAUDE_CODE_ENTRYPOINT"] = "sdk-cli"
    assert hook(payload, registry) is None                                        # headless: never interrupts
    os.environ["CLAUDE_CODE_ENTRYPOINT"] = "cli"
    assert hook({**payload, "stop_hook_active": True}, registry) is None
    assert hook(payload, {}) is None
    assert "t::another" in (hook(payload, registry) or "")                        # attended: interrupts
    assert not lock.exists()                                                      # the lock is released

    logged = [json.loads(line) for line in activity.LOG.read_text().splitlines()]  # one line per real test run
    assert {e["event"] for e in logged} == {"tests_run"} and any(e["broken"] for e in logged)
    assert logged[-1]["project"] == str(root) and logged[-1]["interrupted"] and logged[-1]["failing"] >= 1
    print("tests_on_change: selftest passed")


def main(argv):
    if argv == ["--selftest"]:
        return selftest()
    try:
        message = hook(read_json("/dev/stdin") or {}, read_json(REGISTRY) or {})
    except Exception:  # a broken hook must never trap a session; leave a trace for the self-check
        log_crash("tests_on_change.py")
        return
    if message:  # exit 2 with the message on stderr interrupts Claude, in the background or not
        print(message, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
