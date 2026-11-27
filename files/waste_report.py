#!/usr/bin/env python3
"""Where the Claude Code setup wastes disk, tokens or attention. Uses no AI tokens; reads only.

  waste_report.py [days]     report, looking back 60 (or the given number of) days
  waste_report.py --selftest check this script's own logic

Measures: transcript disk use and growth,
git worktrees (and which are clean, fully merged and untouched for a week), connectors and skills that
cost tokens in every session but were not used, plugins whose hooks cannot start, and what claude-mem
spends. It suggests nothing it cannot measure; deciding what to remove stays with the user.
Reading every recent transcript takes a minute or two.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

HOME = Path.home()
CLAUDE = HOME / ".claude"
HOME_PREFIX = str(HOME).replace("/", "-") + "-"  # how transcript folders spell "under the home folder"
PROJECT_ROOTS = [HOME / "Downloads", HOME / "dev", HOME]  # where the user keeps repositories, one level down
USE = re.compile(r'"name":\s*"(mcp__[^"]+|Skill)"')
SKILL_NAME = re.compile(r'"skill":\s*"([^"]+)"')
TYPED = re.compile(r"<command-name>/([\w:.-]+)</command-name>")  # the user typed it; Claude's own picks have no slash
BUILT_IN = {"model", "loop", "compact", "clear", "init", "goal", "config", "mcp", "resume", "cost", "context", "help",
            "login", "logout", "status", "permissions", "hooks", "agents", "memory", "autocompact", "fast", "effort",
            "plugin", "plugins", "add-dir", "rewind", "export", "doctor", "usage", "exit", "ide", "theme",
            "design"}  # /design is the desktop app's own command (a Design artifact), not a skill file


def size_of(path):
    """Bytes under a path, without following links."""
    total = 0
    for folder, _, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def gb(n):
    return f"{n / 1e9:.1f} GB"


def transcripts(projects, now=None):
    """{"<30", "30-60", ">60": bytes} of everything under the transcripts folder, by age."""
    now, ages = now or time.time(), Counter()
    for folder, _, names in os.walk(projects):
        for name in names:
            try:
                info = os.lstat(os.path.join(folder, name))
            except OSError:
                continue
            days = (now - info.st_mtime) / 86400
            ages["<30" if days < 30 else "30-60" if days < 60 else ">60"] += info.st_size
    return ages


def usage(projects, days, now=None):
    """(connector tool calls by server, skill calls by name, sessions per slash command the user typed) in
    transcripts written in the last `days` days. Typed commands count once per session, built-in ones not at all."""
    since, servers, skills, typed = (now or time.time()) - days * 86400, Counter(), Counter(), Counter()
    for log in Path(projects).glob("**/*.jsonl"):
        try:
            if log.stat().st_mtime < since:
                continue
            lines = open(log, errors="replace")
        except OSError:
            continue
        commands = set()
        with lines:
            for line in lines:
                if "<command-name>/" in line:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        entry = None
                    content = (entry.get("message") or {}).get("content") if isinstance(entry, dict) and entry.get("type") == "user" else None
                    if isinstance(content, str):  # a typed command; one quoted in a tool result sits in a list
                        commands.update(name for name in TYPED.findall(content) if name not in BUILT_IN)
                if '"tool_use"' not in line:
                    continue
                for name in USE.findall(line):
                    if name == "Skill":
                        skills.update(SKILL_NAME.findall(line))
                    else:
                        server = name.split("__")[1]
                        servers[server.split("-")[0] if re.fullmatch(r"[0-9a-f-]{36}", server) else server] += 1
        typed.update(commands)
    return servers, skills, typed


KINDS = ("input", "cache_write", "cache_read", "output")
USAGE_FIELDS = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
                "cache_read": "cache_read_input_tokens", "output": "output_tokens"}


def token_use(projects, days, now=None):
    """Token use per API call made in the last `days` days, each request counted once.

    Returns {"by_project", "by_kind", "by_model": {name: Counter(input, cache_write, cache_read, output)},
    "sessions": [(total, largest context, calls, project, file)]}. A transcript repeats a call's usage on
    every part of the reply, and a forked or resumed session copies its earlier calls, so calls are told apart by
    their request id across all files; the oldest file owns a copied call. "Kind" is "main session" or the
    subagent's type (from the .meta.json next to its transcript).
    """
    since = (now or time.time()) - days * 86400
    since_stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))  # transcripts write UTC, so text order is time order
    by_project, by_kind, by_model, sessions, seen, logs = {}, {}, {}, [], set(), []
    for log in Path(projects).glob("**/*.jsonl"):
        try:
            info = log.stat()
        except OSError:
            continue
        if info.st_mtime >= since:
            logs.append((info.st_birthtime, log))
    for _, log in sorted(logs):
        try:
            lines = open(log, errors="replace")
        except OSError:
            continue
        project = log.relative_to(projects).parts[0]
        kind = "main session"
        if "subagents" in log.relative_to(projects).parts:
            meta = read_meta(log.with_suffix(".meta.json"))
            kind = f"subagent: {meta.get('agentType', 'unknown')}"
        total, largest, calls = 0, 0, 0
        with lines:
            for line in lines:
                if '"usage"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                message = entry.get("message") if isinstance(entry, dict) else None
                usage = message.get("usage") if isinstance(message, dict) else None
                key = entry.get("requestId") or (message or {}).get("id")
                if not isinstance(usage, dict) or not key or key in seen or (entry.get("timestamp") or "") < since_stamp:
                    continue
                seen.add(key)
                counts = Counter({kind_: int(usage.get(field) or 0) for kind_, field in USAGE_FIELDS.items()})
                for table, name in ((by_project, project), (by_kind, kind), (by_model, message.get("model") or "?")):
                    table.setdefault(name, Counter()).update(counts)
                context = counts["input"] + counts["cache_write"] + counts["cache_read"]
                total, largest, calls = total + context + counts["output"], max(largest, context), calls + 1
        if calls:
            sessions.append((total, largest, calls, project, log.name))
    return {"by_project": by_project, "by_kind": by_kind, "by_model": by_model, "sessions": sorted(sessions, reverse=True)}


def read_meta(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def token_lines(use, days):
    """Plain report lines for token_use(): what was processed, by group, and how much long sessions weigh."""
    def total(counts):
        return sum(counts.values())

    def m(n):
        return f"{n / 1e6:,.1f}M"

    everything = Counter()
    for counts in use["by_kind"].values():
        everything.update(counts)
    grand = total(everything) or 1
    lines = [f"Tokens, last {days} days: {m(grand)} processed: cache reads {m(everything['cache_read'])}, cache writes "
             f"{m(everything['cache_write'])}, uncached input {m(everything['input'])}, output {m(everything['output'])}."]
    for title, table, shown in (("By kind", "by_kind", 6), ("By project", "by_project", 6), ("By model", "by_model", 5)):
        top = sorted(use[table].items(), key=lambda item: -total(item[1]))[:shown]
        lines.append(f"  {title}: " + "; ".join(f"{name.replace(HOME_PREFIX, '')} {100 * total(c) / grand:.0f}% "
                                               f"(output {m(c['output'])})" for name, c in top))
    sessions = use["sessions"]
    big = [s for s in sessions if s[1] > 150_000]
    lines.append(f"  Sessions and subagents: {len(sessions)}; {len(big)} reached a context over 150k tokens and processed "
                 f"{100 * sum(s[0] for s in big) / grand:.0f}% of all tokens. Largest: " + "; ".join(
                     f"{p.replace(HOME_PREFIX, '')} {m(t)} in {c:,} calls (context up to {x // 1000}k)"
                     for t, x, c, p, _ in sessions[:3]))
    return lines


def listed_skills(skills_dir, settings):
    """{name: listing characters} for the user's own skills that are in every session's skill list."""
    hidden = {k for k, v in settings.get("skillOverrides", {}).items() if v != "on"}
    found = {}
    for file in Path(skills_dir).glob("*/SKILL.md"):
        name = file.parent.name
        front = re.match(r"---\n(.*?)\n---", file.read_text(errors="replace")[:8000], re.S)
        front = front.group(1) if front else ""
        if name in hidden or re.search(r"^disable-model-invocation:\s*true", front, re.M):
            continue
        description = re.search(r"^description:\s*(.*?)(?=^\w[\w-]*:|\Z)", front, re.S | re.M)
        found[name] = 40 + min(1536, len(" ".join(description.group(1).split())) if description else 0)
    return found


def git(*arguments, cwd):
    environment = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        result = subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, env=environment, timeout=60)
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def worktrees(repo, now=None):
    """Counter of a repository's worktrees: stale (clean, all commits in the checked-out branch, untouched for
    7+ days), uncommitted, unmerged, recent, unreadable; plus "bytes" and "stale_bytes". Separately, "old_branch"
    and "old_branch_bytes": on a named branch, no changes or untracked files at all, untouched for 30+ days.
    Removing those loses no commit (they stay on the branch)."""
    now, found, entries, current = now or time.time(), Counter(), [], {}
    for line in git("worktree", "list", "--porcelain", cwd=repo)[1].splitlines() + [""]:
        if line:
            key, _, value = line.partition(" ")
            current[key] = value
        elif current:
            entries.append(current)
            current = {}
    for entry in entries[1:]:  # the first is the main checkout
        path = entry.get("worktree", "")
        if not os.path.isdir(path):
            found["unreadable"] += 1
            continue
        code, head = git("rev-parse", "HEAD", cwd=path)
        if code:
            found["unreadable"] += 1
            continue
        bytes_ = size_of(path)
        found["bytes"] += bytes_
        code, ahead = git("rev-list", "--count", f"HEAD..{head}", cwd=repo)
        _, last = git("log", "-1", "--format=%ct", head, cwd=repo)
        age = (now - int(last)) / 86400 if last.isdigit() else 0
        changes = git("status", "--porcelain", cwd=path)[1]
        if changes and any(not line.startswith("??") for line in changes.splitlines()):
            found["uncommitted"] += 1
        elif code or ahead != "0":
            found["unmerged"] += 1
        elif age < 7:
            found["recent"] += 1
        else:
            found["stale"] += 1
            found["stale_bytes"] += bytes_
        if "branch" in entry and not changes and age >= 30:
            found["old_branch"] += 1
            found["old_branch_bytes"] += bytes_
    return found


def plugin_skills(settings, used):
    """{plugin: (listed skills, listing characters)} for enabled plugins none of whose skills were used."""
    installs = read_meta(CLAUDE / "plugins" / "installed_plugins.json").get("plugins", {})  # none installed: no file
    found = {}
    for key, versions in installs.items():
        if settings.get("enabledPlugins", {}).get(key) is not True or not versions:
            continue
        listed = listed_skills(Path(versions[0]["installPath"]) / "skills", {})
        plugin = key.split("@")[0]
        if listed and not any(k.startswith(plugin + ":") or k in listed for k in used):
            found[key] = (len(listed), sum(listed.values()))
    return found


def repositories():
    """Git repositories one level under the usual project folders that have worktrees."""
    found = set()
    for top in PROJECT_ROOTS:
        try:
            children = [top / name for name in os.listdir(top)]
        except OSError:
            continue
        for child in children:
            if (child / ".git").is_dir() and (child / ".git" / "worktrees").is_dir():
                found.add(child)
    return sorted(found)


def claude_mem(database, days, now=None):
    """(notes, tokens) claude-mem wrote in the last `days` days, or None without its database."""
    if not Path(database).is_file():
        return None
    since = (now or time.time()) - days * 86400
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
            notes, tokens = db.execute("select count(*), coalesce(sum(discovery_tokens), 0) from observations "
                                       "where created_at_epoch >= ?", (since * 1000,)).fetchone()
        return notes, tokens
    except sqlite3.Error:
        return None


def report(days=60):
    lines = [f"Waste report, {time.strftime('%Y-%m-%d %H:%M')}, looking back {days} days"]
    settings = read_meta(CLAUDE / "settings.json")

    ages = transcripts(CLAUDE / "projects")
    keep = settings.get("desktopSessionCleanupPeriodDays", 0)
    lines.append(f"Transcripts: {gb(sum(ages.values()))} ({gb(ages['<30'])} written in the last 30 days, "
                 f"{gb(ages['30-60'])} 30-60 days old, {gb(ages['>60'])} older). Desktop sessions kept: "
                 f"{f'{keep} days' if keep else 'forever'}.")

    total = stale = old = old_count = 0
    for repo in repositories():
        counts = worktrees(repo)
        if not sum(v for k, v in counts.items() if "bytes" not in k):
            continue
        total += counts["bytes"]
        stale += counts["stale_bytes"]
        old, old_count = old + counts["old_branch_bytes"], old_count + counts["old_branch"]
        lines.append(f"  {repo.name}: worktrees {gb(counts['bytes'])}: {counts['old_branch']} old and clean on a branch "
                     f"({gb(counts['old_branch_bytes'])}), {counts['unmerged']} with commits outside the checked-out "
                     f"branch, {counts['uncommitted']} with uncommitted work, {counts['recent']} recent, "
                     f"{counts['unreadable']} unreadable")
    lines.insert(2, f"Worktrees: {gb(total)}. Removable without losing a commit (on a named branch, no changes or "
                    f"untracked files, untouched 30+ days): {old_count} ({gb(old)}); fully merged and stale: {gb(stale)}.")

    lines += token_lines(token_use(CLAUDE / "projects", 30), 30)
    servers, skills, typed = usage(CLAUDE / "projects", days)
    lines.append("Typed by hand (sessions; a skill typed often may need a better description to trigger by itself): "
                 + (", ".join(f"/{name} {count}" for name, count in typed.most_common(12)) or "none"))
    configured = sorted(read_meta(HOME / ".claude.json").get("mcpServers", {}))
    lines.append("Connectors (tool calls): " + ", ".join(f"{name} {servers.get(name, 0)}" for name in configured)
                 + "; claude.ai connectors by id: " + ", ".join(f"{k} {v}" for k, v in servers.most_common()
                                                                 if k not in configured and re.fullmatch(r"[0-9a-f]{8}", k)))
    listed = listed_skills(CLAUDE / "skills", settings)
    unused = {name: chars for name, chars in listed.items() if not any(k == name or k.endswith(":" + name) for k in skills)}
    lines.append(f"Your skills in every session's list: {len(listed)} (~{sum(listed.values()) // 4:,} tokens); never used: "
                 f"{len(unused)} (~{sum(unused.values()) // 4:,} tokens){': ' + ', '.join(sorted(unused)) if unused else ''}")
    idle = plugin_skills(settings, skills)
    lines.append("Enabled plugins whose skills were never used: " + (", ".join(
        f"{key} ({count} skills, ~{chars // 4:,} tokens)" for key, (count, chars) in sorted(idle.items())) or "none"))

    try:
        sys.path.insert(0, str(CLAUDE))
        import selfcheck
        broken = selfcheck.check_plugins()
    except Exception as error:  # the report must still print
        broken = [f"(plugin check could not run: {error!r})"]
    lines.append("Plugins with hooks that cannot start: " + ("; ".join(broken) if broken else "none"))

    memory = claude_mem(HOME / ".claude-mem" / "claude-mem.db", 7)
    if memory and settings.get("enabledPlugins", {}).get("claude-mem@thedotmack") is True:
        lines.append(f"claude-mem, last 7 days: {memory[0]:,} notes, {memory[1]:,} tokens read to write them")
    return "\n".join(lines)


def selftest():
    root = Path(tempfile.mkdtemp())
    projects, skills = root / "projects", root / "skills"
    (projects / "p").mkdir(parents=True)
    now = time.time()
    use = lambda name, extra=None: json.dumps({"message": {"content": [{"type": "tool_use", "name": name, "input": extra or {}}]}})  # noqa: E731
    (projects / "p" / "a.jsonl").write_text("\n".join([
        use("mcp__database__execute_sql"), use("mcp__database__list_tables"),
        use("mcp__0a1b2c3d-0000-4000-8000-000000000000__get_screenshot"),
        use("Skill", {"skill": "research"}), use("Skill", {"skill": "superpowers:brainstorming"}),
        '{"note": "mcp__tracker__x mentioned, not called"}']) + "\n")
    typed_line = lambda text: json.dumps({"type": "user", "message": {"content": text}})  # noqa: E731
    (projects / "p" / "b.jsonl").write_text("\n".join([
        typed_line("<command-name>/scraper</command-name>"), typed_line("<command-name>/scraper</command-name>"),
        typed_line("<command-name>/model</command-name>"), typed_line("<command-name>authoring</command-name>"),
        json.dumps({"type": "assistant", "message": {"content": "<command-name>/fake</command-name>"}}),
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "<command-name>/quoted</command-name>"}]}})]) + "\n")
    old = projects / "p" / "old.jsonl"
    old.write_text(use("mcp__tracker__list_sites") + "\n")
    os.utime(old, (now - 90 * 86400, now - 90 * 86400))
    servers, used, typed = usage(projects, 60, now)
    assert typed == Counter({"scraper": 1}), typed                      # once per session; built-ins, Claude's picks, quotes skipped
    assert servers == Counter({"database": 2, "0a1b2c3d": 1}), servers     # old transcripts and mere mentions do not count
    assert used == Counter({"research": 1, "superpowers:brainstorming": 1}), used
    ages = transcripts(projects, now)
    assert ages[">60"] == old.stat().st_size and ages["<30"] > 0
    stamp = lambda days_ago: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - days_ago * 86400))  # noqa: E731
    call = lambda request, cached, out, model="claude-opus-5-5", days_ago=1: json.dumps({"type": "assistant", "requestId": request, "timestamp": stamp(days_ago), "message": {  # noqa: E731
        "id": "m" + request, "model": model, "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0,
                                                       "cache_read_input_tokens": cached, "output_tokens": out}}})
    session = projects / "p" / "s.jsonl"
    session.write_text("\n".join([call("r1", 100_000, 10), call("r1", 100_000, 10), call("r2", 200_000, 20),
                                  call("r0", 900_000, 90, days_ago=31)]) + "\n")  # a recent file still holds old calls
    fork = projects / "p" / "a-fork.jsonl"  # sorts first by name, but was made after the session it copies
    fork.write_text("\n".join([call("r1", 100_000, 10), call("r2", 200_000, 20), call("r4", 1_000, 0)]) + "\n")
    (projects / "p" / "s" / "subagents").mkdir(parents=True)
    (projects / "p" / "s" / "subagents" / "agent-x.jsonl").write_text(call("r3", 5_000, 5, "claude-sonnet-5-5") + "\n")
    (projects / "p" / "s" / "subagents" / "agent-x.meta.json").write_text('{"agentType": "goldfish-diff"}')
    (projects / "p" / "s" / "subagents" / "workflows" / "wf_1").mkdir(parents=True)
    (projects / "p" / "s" / "subagents" / "workflows" / "wf_1" / "agent-y.jsonl").write_text(call("r5", 7_000, 0) + "\n")
    use = token_use(projects, 30, now)
    assert use["by_kind"]["subagent: unknown"]["cache_read"] == 7_000   # a workflow's agents sit deeper, and are no main session
    assert use["by_kind"]["main session"]["cache_read"] == 301_000      # repeated parts and forked copies count once, r0 is too old
    assert use["by_kind"]["subagent: goldfish-diff"]["output"] == 5
    assert use["by_model"]["claude-sonnet-5-5"]["cache_read"] == 5_000 and use["by_project"]["p"]["output"] == 35
    assert [s[1:] for s in use["sessions"] if not s[4].startswith("agent-")] == [  # (largest context, calls, project, file)
        (200_001, 2, "p", "s.jsonl"), (1_001, 1, "p", "a-fork.jsonl")], use["sessions"]
    text = "\n".join(token_lines(use, 30))
    assert "subagent: goldfish-diff" in text and "1 reached a context over 150k" in text, text
    for name, extra in (("brainstorming", ""), ("lonely", ""), ("quiet", "disable-model-invocation: true\n"), ("hidden", "")):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"---\nname: {name}\n{extra}description: does {name} things\n---\nbody\n")
    listed = listed_skills(skills, {"skillOverrides": {"hidden": "user-invocable-only"}})
    assert set(listed) == {"brainstorming", "lonely"}, listed            # hidden and model-disabled skills cost nothing
    repo = root / "repo"
    run = lambda *a, cwd=repo: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid",  # noqa: E731
                                               "-c", "commit.gpgsign=false", *a], cwd=cwd, check=True, capture_output=True)
    repo.mkdir()
    run("init", "-q")
    (repo / "f.txt").write_text("x")
    run("add", "-A")
    os.environ["GIT_COMMITTER_DATE"] = "2020-01-01T00:00:00"  # age is read from the commit date
    run("commit", "-qm", "base", "--date", "2020-01-01T00:00:00")
    del os.environ["GIT_COMMITTER_DATE"]
    for name in ("stale", "dirty", "ahead"):
        run("worktree", "add", "-q", "-b", name, str(root / name))
    (root / "dirty" / "f.txt").write_text("changed")
    (root / "ahead" / "g.txt").write_text("y")
    run("add", "-A", cwd=root / "ahead")
    run("commit", "-qm", "more", cwd=root / "ahead")
    counts = worktrees(repo, now)
    assert (counts["stale"], counts["uncommitted"], counts["unmerged"], counts["recent"]) == (1, 1, 1, 0), counts
    assert counts["old_branch"] == 1, counts                             # only "stale": "dirty" has changes, "ahead" is new
    (root / "stale" / "untracked.txt").write_text("keep me")
    assert worktrees(repo, now)["old_branch"] == 0                       # an untracked file rules it out
    assert claude_mem(root / "missing.db", 7) is None
    print("waste_report: selftest passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    else:
        print(report(int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 60))
