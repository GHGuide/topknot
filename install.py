#!/usr/bin/env python3
"""Install topknot into ~/.claude. Keeps every setting you already have; safe to run again.

  install.py               install
  install.py --dry-run     say what would change and change nothing
  install.py --home DIR    install under DIR instead of your home folder (to try it out first)
  install.py --no-history  do not make ~/.claude a local git repository
  install.py --all         also install the companion tools that are missing (other people's plugins and
                           skills, listed in COMPANIONS), by running each one's own install commands
  install.py --suggest     change nothing: say what else is worth setting up, with the commands

What it does: copies the scripts in files/ into ~/.claude, adds their hooks and five settings to
settings.json (only where you have none), and puts the working rules into ~/.claude/CLAUDE.md between
two marker lines. A file or setting it replaces is first copied to ~/.claude/backups/.
The plan-review hook and the EGM rules are added only when the EGM plugin is installed, and the rule for
each other companion tool (see COMPANIONS) only once that tool is there: run this again after adding one.
Without --all it installs nobody else's tools: it ends by suggesting them, with the commands to run.
"""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = HERE / "files"
PLAN_HOOK = "hooks/egm-goldfish-nudge.sh"
YOURS_WINS = {"statusline.sh"}  # a name you may well have used yourself: never replaced
START, END = "<!-- topknot:start -->", "<!-- topknot:end -->"
SETTINGS = {"autoCompactWindow": 400000, "desktopSessionCleanupPeriodDays": 90}
ENV = {"CLAUDE_CODE_SUBAGENT_MODEL": "sonnet", "CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL": "sonnet"}
# (event, matcher, script, runs under python, timeout in seconds, runs in the background and wakes Claude on a failure)
HOOKS = [
    ("Stop", None, "selfcheck.py", True, 300, True),
    ("Stop", None, "tests_on_change.py", True, 2000, True),
    ("Stop", None, "reuse_check.py", True, 120, True),
    ("PreCompact", None, "hooks/precompact-keep.sh", False, 10, False),
    ("PostToolUse", "Write", PLAN_HOOK, False, 10, False),
]


def merged(settings, claude, python, with_egm, with_status):
    """Add this setup's settings and hooks to `settings` where it has none. Return what was done, in words."""
    said = []
    for key, value in SETTINGS.items():
        if key in settings:
            said.append(f"kept your {key}: {settings[key]}")
        else:
            settings[key] = value
            said.append(f"set {key} to {value}")
    env = settings.setdefault("env", {})
    for key, value in ENV.items():
        if key in env:
            said.append(f"kept your {key}: {env[key]}")
        else:
            env[key] = value
            said.append(f"set {key} to {value}")
    if not with_status:
        said.append("status line not set: it needs zsh and this setup's statusline.sh")
    elif settings.get("statusLine"):
        said.append("kept your status line")
    else:
        settings["statusLine"] = {"type": "command", "command": shlex.quote(str(claude / "statusline.sh"))}
        said.append("set the status line")
    hooks = settings.setdefault("hooks", {})
    for event, matcher, script, under_python, timeout, wakes in HOOKS:
        if script == PLAN_HOOK and not with_egm:
            continue
        groups = hooks.setdefault(event, [])
        if any(Path(script).name in hook.get("command", "") for group in groups for hook in group.get("hooks", [])):
            said.append(f"{event} hook for {script} is already there")
            continue
        path = shlex.quote(str(claude / script))  # a home folder with a space in its name must still work
        command = f"{shlex.quote(python)} {path}" + (" stop-hook" if script == "selfcheck.py" else "") if under_python else path
        hook = {"type": "command", "command": command, "timeout": timeout, **({"asyncRewake": True} if wakes else {})}
        groups.append({**({"matcher": matcher} if matcher else {}), "hooks": [hook]})
        said.append(f"added the {event} hook for {script}")
    return said


OFFICIAL = ("claude-plugins-official", "anthropics/claude-plugins-official")
# Other people's tools this setup is used with, in the order worth adding them. "marketplace" is (name, repository);
# "before" lists (program it provides, command), run only when that program is missing.
# "tried" names what was run in an empty home folder on 2026-11-27 with Claude Code 2.1.319; the rest was not re-run.
COMPANIONS = [
    {"name": "pyright-lsp", "kind": "plugin", "title": "Python type checking (pyright-lsp)", "when": "if you write Python",
     "why": "Live type errors while Claude edits: a free check that comes before any paid review.",
     "before": [("pyright-langserver", "npm install -g pyright")], "marketplace": OFFICIAL,
     "tried": "the two claude commands; not the npm install"},
    {"name": "typescript-lsp", "kind": "plugin", "title": "TypeScript type checking (typescript-lsp)",
     "when": "if you write TypeScript or JavaScript",
     "why": "The same free check for .ts and .js files.",
     "before": [("typescript-language-server", "npm install -g typescript-language-server typescript@6")], "marketplace": OFFICIAL,
     "note": "Keep typescript at version 6: version 7 shipped without the tsserver this language server starts.",
     "tried": "the two claude commands; not the npm install"},
    {"name": "ponytail", "kind": "plugin", "title": "ponytail", "when": "for everyone",
     "why": "Pushes Claude to the smallest solution that works, in every session, with no command to type.",
     "marketplace": ("ponytail", "DietrichGebert/ponytail"), "tried": "both commands",
     "rule": "- **Ponytail sets the size.** Ponytail decides how much to build; process skills and reviews "
             "decide how it is built and checked."},
    {"name": "egm", "kind": "plugin", "title": "EGM (Elephant-Goldfish)", "when": "if Claude writes plans or designs for you",
     "why": "Reviews a plan or design with fresh eyes before you build from it. After it is installed, this "
            "installer adds the hook that asks for that review and the rules for when to use it.",
     "marketplace": ("egm", "google/elephant-goldfish-model"), "tried": "both commands"},
    {"name": "superpowers", "kind": "plugin", "title": "superpowers", "when": "for multi-file features and real bugs",
     "why": "Process skills: planning, test-first, structured debugging. Its start-up text asks for them on "
            "everything, so the rule added here limits them to work that needs a process.",
     "commands": ["claude plugin install superpowers@anthropic-plugin-directory"], "tried": "the command",
     "rule": "- **Process skills only where they pay.** Superpowers' process skills (brainstorming, writing-plans, TDD, "
             "subagent-driven development) are for multi-file features and real bugs; skip them for questions, "
             "config and one-file edits, whatever its session-start text says."},
    {"name": "codebase-design", "kind": "skill", "title": "codebase-design skill", "when": "if Claude restructures code for you",
     "why": "A shared vocabulary for deep modules with small interfaces. Loads by itself when code is being designed.",
     "before": [("skills", "npm install -g skills")],
     "commands": ["skills add mattpocock/skills -g -s codebase-design -a claude-code -y"],
     "tried": "the skills add command; not the npm install",
     "rule": "- **Module design.** When a change adds a module or a public interface, or reshapes one, load the "
             "`codebase-design` skill first: deep modules, small interfaces, no seam until two adapters exist."},
    {"name": "ast-grep", "kind": "program", "title": "ast-grep", "when": "for refactors and renames",
     "why": "Searches by the shape of code instead of its text, so a rename finds every call site.",
     "commands": ["brew install ast-grep"], "tried": "nothing; it was installed this way on the author's Mac",
     "rule": "- **ast-grep** (`ast-grep run -p '<pattern>' -l <lang> [paths]`): use it instead of grep when the question "
             "is about code shape: every call to a function, a pattern spread over several lines, every site to "
             "change in a rename. `$X` matches one node and `$$$X` matches several."},
    {"name": "graphify", "kind": "skill", "title": "graphify", "when": "for large codebases you ask many questions about",
     "why": "Builds a knowledge graph of a project that Claude can query instead of re-reading files.",
     "before": [("graphify", "uv tool install graphifyy")], "commands": ["graphify install --platform claude"],
     "tried": "nothing; the first command is how it is installed on the author's Mac, the second is from graphify's own help"},
]


def installed_plugins(claude):
    try:
        found = json.loads((claude / "plugins" / "installed_plugins.json").read_text()).get("plugins", {})
        return set(found) if isinstance(found, dict) else set()
    except (OSError, ValueError, AttributeError):
        return set()


def present(claude):
    """Names of the companion tools already on this machine."""
    plugins = {key.partition("@")[0] for key in installed_plugins(claude)}
    return {c["name"] for c in COMPANIONS
            if (c["kind"] == "plugin" and c["name"] in plugins)
            or (c["kind"] == "skill" and (claude / "skills" / c["name"]).exists())
            or (c["kind"] == "program" and shutil.which(c["name"]))}


def known_marketplaces(claude):
    try:
        return set(json.loads((claude / "plugins" / "known_marketplaces.json").read_text()))
    except (OSError, ValueError, TypeError):
        return set()


def steps(companion, marketplaces):
    """The commands that install one companion, leaving out what is already there. Adds its marketplace to the set."""
    commands = [command for provides, command in companion.get("before", []) if not shutil.which(provides)]
    if "marketplace" in companion:
        name, repository = companion["marketplace"]
        if name not in marketplaces:
            commands.append(f"claude plugin marketplace add {repository}")
            marketplaces.add(name)  # one add serves every later plugin from the same marketplace
        commands.append(f"claude plugin install {companion['name']}@{name}")
    return commands + companion.get("commands", [])


def add_companions(claude, dry):
    """Install every companion tool that is missing by running its own install commands. Return what happened.

    A command whose program is not on this machine (npm, brew, uv) skips that tool and says so; a command that
    fails stops that tool only. The commands act on the home folder that `claude` is in.
    """
    said, listed = [], known_marketplaces(claude)
    environment = {**os.environ, "HOME": str(claude.parent)}
    for companion in COMPANIONS:
        if companion["name"] in present(claude):
            continue
        for command in steps(companion, listed if dry else known_marketplaces(claude)):
            words = shlex.split(command)
            if not shutil.which(words[0]):
                said.append(f"skipped {companion['title']}: it needs `{words[0]}`, which is not installed")
                break
            if dry:
                said.append(f"would run: {command}")
                continue
            try:
                done = subprocess.run(words, env=environment, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
                problem = (done.stdout + done.stderr).strip().splitlines()[-1:] if done.returncode else None
            except (OSError, subprocess.TimeoutExpired) as error:
                problem = [repr(error)]
            if problem is not None:
                said.append(f"{companion['title']} not installed: `{command}` failed: {' '.join(problem)[:200]}")
                break
        else:
            if not dry:
                said.append(f"installed {companion['title']}")
    return said


def suggestions(claude):
    """What else is worth setting up under this ~/.claude, in order, as text. Reads only."""
    have = present(claude)
    marketplaces = known_marketplaces(claude)
    lines = [f"Suggestions for {claude}", ""]
    if have:
        lines += ["Already there: " + ", ".join(c["title"] for c in COMPANIONS if c["name"] in have), ""]
    missing = [c for c in COMPANIONS if c["name"] not in have]
    if missing:
        lines += ["Other people's tools this setup is used with. Each is its own project: read its repository before",
                  "installing, because a plugin's hooks and a skill's instructions run with your permissions.", ""]
    for number, companion in enumerate(missing, 1):
        commands = steps(companion, marketplaces)
        lines += [f"{number}. {companion['title']}, {companion['when']}", f"   Why: {companion['why']}",
                  *(f"     {command}" for command in commands)]
        if "note" in companion:
            lines.append(f"   Note: {companion['note']}")
        lines += [f"   Tried in an empty home folder: {companion['tried']}.", ""]
    if missing:
        lines += ["`python3 install.py --all` runs all of these for you and then adds the rule that goes with each tool.",
                  "After adding any by hand, run install.py again for the same effect.", ""]
    own = []
    if not (claude / "selfcheck.py").exists():
        own.append("This setup is not installed here yet: python3 install.py")
    try:
        registered = json.loads((claude / "tests_on_change.json").read_text())
    except (OSError, ValueError):
        registered = {}
    if not registered:
        own.append("No project's tests are registered. In a project with a fast test suite, ask Claude: "
                   '"register this project\'s tests in ~/.claude/tests_on_change.json".')
    if not (claude / "scheduled-tasks" / "weekly-setup-review").exists():
        own.append(f'No weekly review is scheduled. Ask Claude: "create a weekly scheduled task from {HERE / "weekly-setup-review.md"}".')
    if not (claude / "state" / "waste-report.log").exists():
        own.append("The waste report has not been saved yet. Run it once to see where your tokens go: "
                   "mkdir -p ~/.claude/state && python3 ~/.claude/waste_report.py | tee -a ~/.claude/state/waste-report.log")
    own.append("If the self-check says the skill list is over its budget, hide skills you never use with "
               '"skillOverrides" in settings.json (your own skills only; for a plugin\'s skills, disable the plugin).')
    own.append("Left to you: the main model and effort level. Only subagents that name no model are set to Sonnet.")
    return "\n".join(lines + ["This setup itself:", *(f"  - {line}" for line in own)])


def misshapen(settings):
    """Why this settings.json cannot be merged into, or None. Checked before anything is copied."""
    if not isinstance(settings, dict):
        return "it is not an object"
    if not isinstance(settings.get("env", {}), dict) or not isinstance(settings.get("hooks", {}), dict):
        return '"env" and "hooks" must be objects'
    for event, groups in settings.get("hooks", {}).items():
        if not isinstance(groups, list) or not all(
                isinstance(group, dict) and isinstance(group.get("hooks", []), list)
                and all(isinstance(hook, dict) for hook in group.get("hooks", [])) for group in groups):
            return f'"hooks" for {event} is not a list of hook groups'
    return None


def rules_text(have):
    """The rules block: the working rules, one line for each companion tool that is there, and EGM's own rules."""
    extra = [c["rule"] for c in COMPANIONS if c["name"] in have and "rule" in c]
    text = "\n".join([(HERE / "rules.md").read_text().strip(), *extra])
    text += (HERE / "rules-egm.md").read_text() if "egm" in have else ""
    return f"{START}\n{text.strip()}\n{END}\n"


def with_rules(existing, block):
    """The CLAUDE.md text with this setup's block added, or replaced when an earlier install put one there."""
    if START in existing and END in existing[existing.index(START):]:
        rest = existing[existing.index(END, existing.index(START)) + len(END):].lstrip("\n")
        return existing[:existing.index(START)] + block + ("\n" + rest if rest else "")
    return (existing.rstrip("\n") + "\n\n" if existing.strip() else "") + block


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--no-history", action="store_true")
    parser.add_argument("--suggest", action="store_true")
    parser.add_argument("--all", action="store_true")
    options = parser.parse_args()
    claude = options.home.expanduser().resolve() / ".claude"
    if options.suggest:
        return print(suggestions(claude))
    backups = claude / "backups" / f"topknot-{time.strftime('%Y%m%d-%H%M%S')}"
    dry = options.dry_run
    said = []

    settings_file = claude / "settings.json"

    def read_settings():
        try:
            found = json.loads(settings_file.read_text()) if settings_file.exists() else {}
        except ValueError as error:
            sys.exit(f"{settings_file} is not valid JSON ({error}). Fix it first; this installer changed nothing in it.")
        if misshapen(found):
            sys.exit(f"{settings_file} cannot be merged into: {misshapen(found)}. Fix it first; this installer changed nothing in it.")
        return found

    settings = read_settings()  # before anything is copied or installed
    for tool in ("jq", "git"):
        if not shutil.which(tool):
            said.append(f"WARNING: `{tool}` is not installed; " + ("the shell hooks and the status line need it"
                                                                   if tool == "jq" else "there will be no setup history"))
    if options.all:  # first, so the rules and the plan-review hook below already see what was added
        said += add_companions(claude, dry)
        settings = read_settings()  # the plugin installs write their own entries there: merge into those, never over them
    have = present(claude)
    with_egm = "egm" in have
    said.append("EGM plugin found: adding the plan-review hook and the EGM rules" if with_egm
                else "EGM plugin not there: plan-review hook and EGM rules left out (they are added once it is installed)")

    def keep(path):
        """Copy a file about to be changed into the backup folder."""
        if not dry:
            (backups / path.relative_to(claude)).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backups / path.relative_to(claude))

    def write(path, text):
        if not dry:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".installing")
            partial.write_text(text)
            os.replace(partial, path)

    for source in sorted(p for p in FILES.rglob("*") if p.is_file()):
        relative = source.relative_to(FILES)
        if str(relative) == PLAN_HOOK and not with_egm:
            continue
        target = claude / relative
        if target.exists() and target.read_bytes() == source.read_bytes():
            continue
        if target.exists() and str(relative) in YOURS_WINS:
            said.append(f"kept your {relative}: it differs from this setup's (delete it and run again to take this one)")
            continue
        if target.exists():
            keep(target)
            said.append(f"replaced {relative} (your copy is in the backup folder)")
        else:
            said.append(f"added {relative}")
        if not dry:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

    registry = claude / "tests_on_change.json"
    if not registry.exists():
        write(registry, "{}\n")
        said.append("added an empty tests_on_change.json (no project's tests are registered yet)")

    before = json.dumps(settings, sort_keys=True)
    ours = FILES / "statusline.sh"  # set the status line only when the script it would run is this setup's
    status = claude / "statusline.sh"
    with_status = bool(shutil.which("zsh")) and (status.read_bytes() == ours.read_bytes() if status.exists() else dry)
    said += merged(settings, claude, shutil.which("python3") or sys.executable, with_egm, with_status)
    if json.dumps(settings, sort_keys=True) != before:
        if settings_file.exists():
            keep(settings_file)
        write(settings_file, json.dumps(settings, indent=2) + "\n")

    rules_file = claude / "CLAUDE.md"
    existing = rules_file.read_text() if rules_file.exists() else ""
    updated = with_rules(existing, rules_text(have))
    if updated != existing:
        if rules_file.exists():
            keep(rules_file)
        write(rules_file, updated)
        said.append("put the working rules into CLAUDE.md, between the topknot marker lines"
                    + "".join(f"; with the rule for {c['name']}" for c in COMPANIONS if c["name"] in have and "rule" in c))

    if options.no_history or not shutil.which("git"):
        said.append("setup history skipped")
    elif (claude / ".git").exists():
        said.append("~/.claude is already a git repository: left as it is, and the self-check will not commit to it")
    elif (claude / ".gitignore").exists():
        said.append("~/.claude has its own .gitignore: no setup history started")
    else:
        write(claude / ".gitignore", (HERE / "gitignore.txt").read_text())
        if not dry:
            subprocess.run(["git", "-C", str(claude), "init", "-q"], check=False)
        said.append("made ~/.claude a local git repository of the setup files (never add a remote)")

    print(("Would do:" if dry else "Done:") + "".join(f"\n  - {line}" for line in said))
    if not dry:
        print((f"\nWhat it replaced is in: {backups}" if backups.exists() else "")
              + f"\nCheck it: python3 {shlex.quote(str(claude / 'selfcheck.py'))}\n"
              "Sessions already open keep their old settings; new sessions use the new ones.\n")
    print(suggestions(claude) if not dry else "After installing, it lists what else is worth setting up (--suggest).")


def selftest():
    claude = Path("/home/x/.claude")
    settings = {"autoCompactWindow": 200000, "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine.sh"}]}]}}
    merged(settings, claude, "/usr/bin/python3", False, True)
    assert settings["autoCompactWindow"] == 200000 and settings["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "sonnet"
    assert [h["hooks"][0]["command"] for h in settings["hooks"]["Stop"]][:2] == ["mine.sh", "/usr/bin/python3 /home/x/.claude/selfcheck.py stop-hook"]
    assert "PostToolUse" not in settings["hooks"], "no plan-review hook without EGM"
    again = json.dumps(settings)
    merged(settings, claude, "/usr/bin/python3", False, True)
    assert json.dumps(settings) == again, "a second install must change nothing"
    merged(settings, claude, "/usr/bin/python3", True, True)
    assert settings["hooks"]["PostToolUse"][0]["matcher"] == "Write"
    assert misshapen({}) is None and misshapen(settings) is None
    for bad in ([], {"env": None}, {"hooks": None}, {"hooks": {"Stop": [{"hooks": None}]}}, {"hooks": {"Stop": {}}}):
        assert misshapen(bad), bad
    spaced = {}
    merged(spaced, Path("/home/x/a b/.claude"), "/usr/bin/python3", False, True)
    assert shlex.split(spaced["hooks"]["Stop"][0]["hooks"][0]["command"]) == ["/usr/bin/python3", "/home/x/a b/.claude/selfcheck.py", "stop-hook"]
    unset = {}
    merged(unset, claude, "/usr/bin/python3", False, False)
    assert "statusLine" not in unset, "no status line setting without this setup's script"
    assert "Ponytail sets the size" not in rules_text(set()) and "EGM (Elephant-Goldfish)" not in rules_text({"ponytail"})
    both = rules_text({"ponytail", "egm"})
    assert both.count("Ponytail sets the size") == 1 and "EGM (Elephant-Goldfish)" in both and both.endswith(END + "\n")
    empty = Path("/home/x/none/.claude")
    text = suggestions(empty)
    assert text.count("claude plugin marketplace add anthropics/claude-plugins-official") == 1, "one add per marketplace"
    assert "claude plugin install typescript-lsp@claude-plugins-official" in text and "not installed here yet" in text
    assert all(c["title"] in text for c in COMPANIONS if c["name"] not in present(empty))
    would = add_companions(empty, True)
    assert all(line.startswith(("would run: ", "skipped ")) for line in would) and would, would
    assert sum("marketplace add anthropics/claude-plugins-official" in line for line in would) <= 1
    block = f"{START}\nnew\n{END}\n"
    assert with_rules(f"{END}\nmine\n", block) == f"{END}\nmine\n\n" + block, "an end marker alone is ordinary text"
    assert with_rules("", block) == block and with_rules("mine\n", block) == "mine\n\n" + block
    assert with_rules(f"mine\n\n{START}\nold\n{END}\n\ntheirs\n", block) == "mine\n\n" + block + "\ntheirs\n"
    print("install: selftest passed")


if __name__ == "__main__":
    selftest() if sys.argv[1:] == ["--selftest"] else main()
