#!/usr/bin/env python3
"""Claude Code self-check. Uses no AI tokens.

  selfcheck.py [run] [check ...]  run all (or only the named) checks and print what fails
  selfcheck.py stop-hook          Stop hook: run the full check itself once a changed config has settled
  selfcheck.py weekly             scheduled run; after a failure the next attended turn end checks again

A full passing run stores a fingerprint of the config. The Stop hook compares against it. When hooks,
plugins, skills, connectors or the global TypeScript version changed and nobody has run the check for
ten minutes, the hook runs it itself, in the background, and wakes a session only if something fails:
it exits 2 with the failures on stderr, so wire it with "asyncRewake": true. No session is interrupted
for a healthy setup.
A full passing run also commits the setup files when ~/.claude is a git repository, so there is always
a known-good state to go back to; a run with SELFCHECK_STATE set (a test) never commits. Runs and the
sessions it wakes leave a line in the activity log (activity.py).
Its own tests: python3 ~/.claude/test_selfcheck.py
"""
import contextlib
import hashlib
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    from activity import note
except Exception:  # the log is optional: a missing or broken activity.py must never stop the self-check
    def note(*_args, **_fields):
        pass

HOME = Path.home()
CLAUDE = HOME / ".claude"
SETTINGS = CLAUDE / "settings.json"
PLUGINS = CLAUDE / "plugins" / "installed_plugins.json"
STATE = Path(os.environ.get("SELFCHECK_STATE", CLAUDE / "selfcheck.state.json"))
COMMITS = "SELFCHECK_STATE" not in os.environ  # a run on a throwaway state file must not write the real history
GOLDFISH = CLAUDE / "hooks" / "egm-goldfish-nudge.sh"
LSP_SERVERS = {"pyright-lsp": "pyright-langserver", "typescript-lsp": "typescript-language-server"}
INTERPRETERS = {"bash", "sh", "zsh", "python", "python3", "node"}
FINGERPRINTED_SETTINGS = ("hooks", "enabledPlugins", "skillOverrides", "skillListingBudgetFraction",
                          "skillListingMaxDescChars", "statusLine", "env", "autoCompactWindow")
SETTLE = 600  # seconds a changed config must stay the same before the Stop hook checks it
WAKE = ("The Claude Code setup changed and its self-check now fails. If this session changed the setup (settings, "
        "hooks, plugins, skills or connectors), fix what is listed and rerun `python3 ~/.claude/selfcheck.py`. "
        "If it did not, tell the user in one line and carry on with your own task. Failing:")


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def output_of(cmd, stdin="", timeout=30, env=None):
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, env=env).stdout


def plugin_installs():
    """{plugin key: newest install record} for every installed marketplace plugin."""
    return {key: installs[0] for key, installs in read_json(PLUGINS, {}).get("plugins", {}).items() if installs}


def hook_commands(settings):
    """Yield (event, command) for every command hook and for the status line."""
    for event, groups in settings.get("hooks", {}).items():
        for hook in (h for group in groups for h in group.get("hooks", [])):
            if hook.get("command"):
                yield event, hook["command"]
    status = (settings.get("statusLine") or {}).get("command")
    if status:
        yield "statusLine", status


def script_of(command):
    """The script file a hook command runs: its first word, or the word after an interpreter.

    Returns (path, runs_directly), or None when the command starts with something that is not a path,
    such as `echo`. Later words (arguments, redirect targets) are deliberately ignored.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    via_interpreter = bool(words) and Path(words[0]).name in INTERPRETERS
    words = words[1:] if via_interpreter else words
    if not words or not words[0].startswith(("/", "~")):
        return None
    return Path(words[0]).expanduser(), not via_interpreter


# ---- checks: each returns a list of plain-English failures, empty when fine -------------------

def check_settings():
    settings = read_json(SETTINGS)
    if settings is None:
        return ["settings.json is missing or is not valid JSON"]
    failures = []
    ignored = ignored_by_history([found[0] for _, command in hook_commands(settings) if (found := script_of(command))])
    for event, command in hook_commands(settings):
        script, runs_directly = script_of(command) or (None, False)
        if script and not script.exists():
            failures.append(f"{event} hook points at a missing file: {script}")
        elif script and runs_directly and not os.access(script, os.X_OK):
            failures.append(f"{event} hook is not executable: {script}")
        elif script and script.resolve() in ignored:
            failures.append(f"{event} hook is not in the setup history: add {script.relative_to(CLAUDE)} to "
                            f"the allow-list in {CLAUDE / '.gitignore'}")
    return failures


HISTORY_MARK = "# Version only the hand-maintained setup files"


def keeps_history(folder):
    """True when `folder` is the setup's own repository: a git repository whose .gitignore opens with HISTORY_MARK.

    A person who versions ~/.claude their own way (their dotfiles, perhaps with a remote) has no such line, and
    the self-check then neither commits there nor judges their ignore rules.
    """
    try:
        return (folder / ".git").is_dir() and (folder / ".gitignore").read_text(errors="replace").startswith(HISTORY_MARK)
    except OSError:
        return False


def ignored_by_history(scripts):
    """The scripts inside ~/.claude that its history would never save (ignored, not on the allow-list).

    Asks whether a file would be saved, not whether it already is: a new script is saved by the next passing run.
    """
    inside = [str(p) for p in scripts if p.is_relative_to(CLAUDE) and p.exists()]
    if not inside or not keeps_history(CLAUDE):
        return set()
    return {Path(line).resolve() for line in output_of(["git", "-C", str(CLAUDE), "check-ignore", *inside]).splitlines()}


def check_goldfish():
    if not GOLDFISH.exists():  # not installed here; a hook wired to a missing file is caught by check_settings
        return []
    session = f"selfcheck{os.getpid()}"
    unlogged = {**os.environ, "ACTIVITY_LOG": os.devnull}  # these made-up plans must not count as real nudges

    def fires(path, lines):
        payload = {"session_id": session, "tool_input": {"file_path": path, "content": "x\n" * lines}}
        return bool(output_of([str(GOLDFISH)], json.dumps(payload), env=unlogged).strip())

    # (plan path, line count, should the hook fire). Order matters: plan_a is rewritten longer.
    cases = [
        ("/x/docs/plan_a.md", 29, False), ("/x/docs/plan_a.md", 30, True), ("/x/docs/plan_a.md", 40, False),
        (str(CLAUDE / "plans" / "x.md"), 40, True), ("/x/docs/superpowers/plans/a.md", 40, True),
        ("/x/src/app.py", 40, False), ("/x/docs/designs/a.md", 40, False), ("/x/docs/plan_b.md", 10, False),
    ]
    try:
        return [f"goldfish hook: {path} with {n} lines should {'fire' if want else 'stay silent'}"
                for path, n, want in cases if fires(path, n) != want]
    finally:
        for marker in Path(os.environ.get("TMPDIR") or "/tmp").glob(f"egm-nudge-{session}-*"):
            marker.unlink()


def check_statusline():
    command = (read_json(SETTINGS, {}).get("statusLine") or {}).get("command")
    if not command:
        return []
    sample = {"model": {"display_name": "SampleModel"}, "context_window": {"used_percentage": 42.3}}
    out = output_of(["/bin/sh", "-c", command], json.dumps(sample))
    return [] if out.strip() else ["status line printed nothing for a sample payload"]  # any status line, not only this one


CONNECTOR_LINE = re.compile(r"^.+?: .+ - \S", re.M)  # "name: command - state"; a setup with no connectors has none


def failing_connectors(listing):
    """Names of connectors that `claude mcp list` reports as failing.

    A failing line reads "name: command - ✘ Failed to connect — REASON". Names may contain spaces
    ("claude.ai Gmail"). "Needs authentication" is not a failure.
    """
    return re.findall(r"^(.+?): .* Failed to connect", listing, re.M)


def check_connectors():
    usual = os.pathsep.join([os.environ.get("PATH", ""), str(HOME / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"])
    claude = shutil.which("claude", path=usual)  # hooks may start with a bare PATH
    if not claude:
        return []
    listing = output_of([claude, "mcp", "list"], timeout=75)
    if "Connected" not in listing:
        return ["`claude mcp list` reported no connected server at all"] if CONNECTOR_LINE.search(listing) else []
    return [f"connector fails to connect: {name}" for name in failing_connectors(listing)]


def lsp_frames(buffer):
    """Yield each complete JSON-RPC message in an LSP byte stream; stop at a partial or foreign frame."""
    while (split := buffer.find(b"\r\n\r\n")) >= 0:
        header = re.search(rb"Content-Length: (\d+)", buffer[:split])
        if not header:
            return
        length = int(header.group(1))
        body, buffer = buffer[split + 4:split + 4 + length], buffer[split + 4 + length:]
        if len(body) < length:
            return
        yield json.loads(body)


def lsp_refusal(command, timeout=15):
    """Start a language server and send `initialize`. Return why it failed, or None when it answered."""
    if not shutil.which(command):
        return "is not installed"
    workspace = tempfile.mkdtemp()
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "processId": os.getpid(), "rootUri": Path(workspace).as_uri(), "capabilities": {}}})
    server = subprocess.Popen([command, "--stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
    to_server, from_server = server.stdin, server.stdout
    assert to_server and from_server  # both are pipes, set just above
    try:
        to_server.write(f"Content-Length: {len(request)}\r\n\r\n{request}".encode())
        to_server.flush()
        received, deadline = b"", time.time() + timeout
        while time.time() < deadline:
            if not select.select([from_server], [], [], 0.5)[0]:
                continue
            chunk = os.read(from_server.fileno(), 65536)
            if not chunk:
                return "exited before answering"
            received += chunk
            for message in lsp_frames(received):
                if message.get("id") == 1:
                    return f"refused to start: {message['error']['message']}" if "error" in message else None
        return f"gave no answer in {timeout}s"
    finally:
        server.kill()
        shutil.rmtree(workspace, ignore_errors=True)


def check_lsp():
    enabled = read_json(SETTINGS, {}).get("enabledPlugins", {})
    failures = []
    for plugin, command in LSP_SERVERS.items():
        if any(key.startswith(plugin + "@") and on is True for key, on in enabled.items()):
            refusal = lsp_refusal(command)
            if refusal:
                failures.append(f"{plugin}: {command} {refusal}")
    return failures


def skill_files(settings):
    """Every skill or command file whose description competes for the session's skill list."""
    enabled = settings.get("enabledPlugins", {})
    roots = [CLAUDE]
    roots += [Path(install["installPath"]) for key, install in plugin_installs().items() if enabled.get(key) is True]
    roots += [d for d in (CLAUDE / "plugins" / "synced").glob("*/*") if enabled.get(d.name + "@synced") is not False]
    for root in roots:
        yield from root.glob("skills/*/SKILL.md")
        yield from root.glob("commands/*.md")


def check_skills():
    settings = read_json(SETTINGS, {})
    cap = settings.get("skillListingMaxDescChars", 1536)
    # ack: budget formula is inferred for a 1M-token model, not documented. It matched two observations.
    budget = int(settings.get("skillListingBudgetFraction", 0.01) * 4_000_000)
    hidden = {name for name, mode in settings.get("skillOverrides", {}).items() if mode != "on"}
    needed = 0
    for file in skill_files(settings):
        name = file.parent.name if file.name == "SKILL.md" else file.stem
        front = re.match(r"---\n(.*?)\n---", file.read_text(errors="replace")[:6000], re.S)
        front = front.group(1) if front else ""
        if name in hidden or re.search(r"^disable-model-invocation:\s*true", front, re.M):
            continue
        description = re.search(r"^description:\s*(.*?)(?=^\w[\w-]*:|\Z)", front, re.S | re.M)
        needed += 40 + min(cap, len(" ".join(description.group(1).split())) if description else 0)
    if needed <= budget:
        return []
    return [f"skill descriptions need about {needed:,} characters but the list budget is about {budget:,}: "
            "some skills will be listed without a description (estimate)"]


def check_egm():
    try:
        rules = (CLAUDE / "CLAUDE.md").read_text(errors="replace")
    except OSError:
        rules = ""
    if "EGM" not in rules:  # nothing sends Claude to EGM, so nothing to vouch for
        return []
    install = plugin_installs().get("egm@egm")
    if not install:
        return ["the EGM plugin is not installed, but CLAUDE.md tells Claude to use it"]
    root = Path(install["installPath"])
    needed = ["docs/claude.md", "skills/egm-lite/SKILL.md", "skills/egm-review/SKILL.md", ".claude-plugin/agents/zoom_out.md"]
    return [f"EGM file missing: {root / name}" for name in needed if not (root / name).exists()]


def check_home():
    return [f"{HOME / name} exists: its rules load into every session started under your home folder"
            for name in ("CLAUDE.md", "AGENTS.md") if os.path.lexists(HOME / name)]


SHELL_WORDS = {"cd", "export", "source", ".", "exec", "if", "for", "[", "test", "true", "false", "echo"}


def plugin_hook_programs(install_path):
    """(event, program) for every command hook a plugin declares in hooks/hooks.json."""
    root = Path(install_path)
    for event, groups in (read_json(root / "hooks" / "hooks.json", {}) or {}).get("hooks", {}).items():
        for hook in (h for group in groups if isinstance(group, dict) for h in group.get("hooks", [])):
            command = hook.get("command") if isinstance(hook, dict) else None
            if not isinstance(command, str) or hook.get("type", "command") != "command":
                continue
            command = command.replace("${CLAUDE_PLUGIN_ROOT}", str(root))
            if "args" in hook:  # the newer form: the command is the program itself
                program = command
            else:
                try:
                    words = shlex.split(command)
                except ValueError:
                    continue
                program = next((w for w in words if "=" not in w), "")  # skip leading VAR=value
            if program and program not in SHELL_WORDS:
                yield event, program


def program_missing(program):
    """True when a hook's program cannot be started: no such file, or not found on the PATH."""
    if "/" in program or program.startswith("~"):
        return not Path(program).expanduser().exists()
    return shutil.which(program) is None


def check_plugins():
    """Every hook an enabled plugin declares points at a program that exists.

    A plugin whose hook program is missing fails at every prompt, tool call and turn end, quietly: one ran a
    program that was never installed and recorded nothing for 39 days.
    """
    enabled = read_json(SETTINGS, {}).get("enabledPlugins", {})
    failures = []
    for key, install in plugin_installs().items():
        if enabled.get(key) is not True:
            continue
        missing = {}
        for event, program in plugin_hook_programs(install["installPath"]):
            if program_missing(program):
                missing.setdefault(program, set()).add(event)
        failures += [f"plugin {key}: its {', '.join(sorted(events))} hooks run `{program}`, which is not installed, "
                     f"so they fail every time" for program, events in sorted(missing.items())]
    return failures


def check_testhook():
    """The tests-on-change Stop hook: its own selftest passes and every registered project is well formed."""
    registry = read_json(CLAUDE / "tests_on_change.json", {})
    failures = [f"tests_on_change.json: `{key}` needs a \"watch\" folder and a \"command\" list"
                for key, entry in registry.items()
                if not (isinstance(entry, dict) and isinstance(entry.get("watch"), (str, list)) and isinstance(entry.get("command"), list))]
    out = output_of([sys.executable, str(CLAUDE / "tests_on_change.py"), "--selftest"])
    if "selftest passed" not in out:
        failures.append("tests_on_change.py --selftest did not pass")
    crashes = CLAUDE / "state" / "hook-errors.log"
    if crashes.is_file() and crashes.stat().st_size:
        failures.append(f"a background hook (test or copy check) crashed in a session: see {crashes}, then delete it")
    return failures


def check_wastereport():
    """The waste report's own selftest passes (the report itself is run by hand: it reads every transcript)."""
    out = output_of([sys.executable, str(CLAUDE / "waste_report.py"), "--selftest"], timeout=120)
    return [] if "selftest passed" in out else ["waste_report.py --selftest did not pass"]


def check_reusecheck():
    """The copy-check Stop hook: its own selftest passes."""
    out = output_of([sys.executable, str(CLAUDE / "reuse_check.py"), "--selftest"], timeout=120)
    return [] if "selftest passed" in out else ["reuse_check.py --selftest did not pass"]


CHECKS = {
    "settings": check_settings, "goldfish": check_goldfish, "statusline": check_statusline,
    "connectors": check_connectors, "lsp": check_lsp, "skills": check_skills, "egm": check_egm, "home": check_home,
    "testhook": check_testhook, "reusecheck": check_reusecheck, "plugins": check_plugins, "wastereport": check_wastereport,
}


# ---- fingerprint and state ---------------------------------------------------------------------

def fingerprint():
    """Hash of everything the checks vouch for. Leaves out settings that change often, such as model."""
    settings = read_json(SETTINGS, {})
    ts_server = shutil.which("typescript-language-server")
    typescript = read_json(Path(ts_server).resolve().parents[2] / "typescript" / "package.json", {}) if ts_server else {}
    scripts = {found[0] for _, command in hook_commands(settings) if (found := script_of(command))}
    scripts |= {Path(__file__).resolve(), CLAUDE / "activity.py"}
    skills_dir = CLAUDE / "skills"
    covered = [
        {key: settings.get(key) for key in FINGERPRINTED_SETTINGS},
        read_json(HOME / ".claude.json", {}).get("mcpServers"),
        read_json(CLAUDE / "tests_on_change.json"),
        {key: install.get("version") for key, install in plugin_installs().items()},
        sorted(p.name for p in skills_dir.iterdir()) if skills_dir.is_dir() else [],
        sorted((str(f), f.stat().st_size) for f in skill_files(settings)),
        typescript.get("version"),
        [hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(scripts) if f.is_file()],
    ]
    return hashlib.sha256(json.dumps(covered, sort_keys=True, default=str).encode()).hexdigest()[:16]


def update_state(**changes):
    """Merge changes into the state file. Written whole then renamed, so a reader never sees half a file.

    The temporary file is this process's own: many sessions end turns at once, and a shared one could be
    written by two of them at the same time.
    """
    partial = STATE.with_suffix(f".{os.getpid()}.tmp")
    partial.write_text(json.dumps({**(read_json(STATE) or {}), **changes}, indent=1) + "\n")
    os.replace(partial, STATE)


def record(failures, source="manual", config=None):
    """Store the verdict of a full run: one run by hand ("manual"), the scheduled one ("weekly") or the Stop hook's ("hook").

    Only a full run may vouch for the whole config. `config` is the fingerprint taken before the checks: a config
    edited while they ran is not the one they vouch for. The verdict is one write, so no turn end sees half of it.
    """
    checked = config or fingerprint()
    verdict = {"passed": None if failures else checked, "failures": failures, "ran_at": time.strftime("%F %T")}
    if failures and source == "weekly":
        verdict["nagged"] = None  # let the Stop hook check once more, so an attended session hears of it
    if failures and source == "hook":
        verdict["nagged"] = checked  # this run says it; a new config or a failed weekly run gets it said again
    update_state(**verdict)
    note("selfcheck", failed=failures, source=source)
    if not failures and COMMITS and checked == fingerprint():  # an unchecked edit made meanwhile is not committed as good
        commit_setup(CLAUDE)


def commit_setup(folder):
    """Commit the setup files in `folder`: a passing full run is a known-good state worth returning to.

    Only when the folder is itself the setup's repository (keeps_history), never a parent's or one the person
    versions their own way. Best effort: nothing to commit, no git
    identity, a slow or failing git are all silently fine. Signing and git hooks are skipped so it cannot
    stop to ask for anything. What is tracked is decided by the folder's .gitignore.
    """
    if not keeps_history(folder):
        return
    git = ["git", "-C", str(folder), "-c", "commit.gpgsign=false"]
    # Without the caller's GIT_* variables: an inherited GIT_DIR would point these commands at another repository.
    plain = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        for arguments in (["add", "-A"], ["commit", "-q", "--no-verify", "-m", "Setup changed; self-check passed"]):
            subprocess.run([*git, *arguments], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=plain)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):  # the killed git held the index lock; left behind it blocks every later commit
            (folder / ".git" / "index.lock").unlink(missing_ok=True)
    except Exception:
        pass


def unattended():
    """Headless and SDK runs have nobody to read a block, and would use up the one nag.

    ack: assumes hooks see the same CLAUDE_CODE_* variables as tools do. If they do not, this is
    always False and the hook runs the check, and can wake a session, in every kind of session.
    """
    return (os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk-")
            or os.environ.get("CLAUDE_CODE_SESSION_ATTENDED") in ("0", "false"))


def due(payload, now=None):
    """Stop-hook decision: the config fingerprint this turn end should check now, or None.

    A config that no full run has passed is checked once it has stayed the same for SETTLE seconds. A setup
    that is being edited belongs to the session editing it, which runs the check itself when it is done; the
    sessions that merely end a turn meanwhile must not be pulled in. Taking the run restarts the same clock,
    and that restart is the claim: other turn ends leave the config alone for another SETTLE seconds, and a
    run that dies without a verdict is retried after that instead of being lost.

    The state file is written whole but not locked: two turn ends in the same few milliseconds can both take
    the run. The check then runs twice, which costs nothing but time.
    """
    if payload.get("stop_hook_active") or unattended():
        return None
    now = time.time() if now is None else now
    state, current = read_json(STATE) or {}, fingerprint()
    if current in (state.get("passed"), state.get("nagged")):
        return None
    pending = state.get("pending")
    since = pending.get("since") if isinstance(pending, dict) and pending.get("config") == current else None
    settled = isinstance(since, (int, float)) and now - since >= SETTLE
    if settled or not isinstance(since, (int, float)):  # taking the run, or seeing this config for the first time
        update_state(pending={"config": current, "since": now})
    return current if settled else None


def stop_hook(payload):
    """Run the full check when it is this turn end's job. Return the failures to wake Claude with, or []."""
    checked = due(payload)
    if not checked:
        return []
    failures = failures_of(CHECKS)
    record(failures, "hook", config=checked)
    if failures:
        note("selfcheck_interrupted")
    return failures


# ---- commands ----------------------------------------------------------------------------------

def failures_of(names):
    failures = []
    for name in names:
        try:
            failures += CHECKS[name]()
        except Exception as error:  # a check that crashes is a failing check, not a crashed self-check
            failures.append(f"the {name} check could not run: {error!r}")
    return failures


def run(names, scheduled=False):
    failures = failures_of(names or CHECKS)
    if not names:
        record(failures, "weekly" if scheduled else "manual")
    count = len(names or CHECKS)
    report = "\n".join(f"FAIL {f}" for f in failures) or f"selfcheck: {count} of {count} checks passed"
    print(f"{time.strftime('%F %T')} weekly\n{report}" if scheduled else report)
    return 1 if failures else 0


def main(argv):
    command, names = (argv[0], argv[1:]) if argv else ("run", [])
    if command == "stop-hook":
        try:  # a broken self-check must never trap a session: any error here ends the turn normally
            failures = stop_hook(read_json("/dev/stdin") or {})
        except Exception:
            return 0
        if failures:  # exit 2 with the message on stderr wakes Claude (the hook runs with "asyncRewake")
            print(WAKE + "".join(f"\n- {failure}" for failure in failures), file=sys.stderr)
            return 2
        return 0
    if command in CHECKS:  # `selfcheck.py lsp` is short for `selfcheck.py run lsp`
        command, names = "run", argv
    if command not in ("run", "weekly"):
        sys.exit(__doc__)
    unknown = [name for name in names if name not in CHECKS]
    if unknown:
        sys.exit(f"unknown check: {', '.join(unknown)}. Known: {', '.join(CHECKS)}")
    return run(names, scheduled=command == "weekly")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
