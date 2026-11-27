# topknot

Tie your Claude Code setup up once and it stays out of your way.

Ponytail keeps the code small. Topknot keeps the setup around it honest: checks run in the background
at the end of each turn and speak up only when something is wrong, long sessions are kept from getting
expensive, and a weekly review says in plain words how it is going. The checks are plain scripts: they
use no AI tokens until one finds a problem. The only standing cost is the rules block in `CLAUDE.md`,
roughly 1,400 tokens read in each session.

Built and measured on one person's Mac over a few weeks of daily use (Claude Code 2.1.319, macOS).
Your numbers will differ: the waste report in here is how you find your own.

## Set it up

```bash
git clone https://github.com/GHGuide/topknot
```

Open Claude Code in that folder and say **set it up**. Claude follows `CLAUDE.md` here: it installs
topknot and the companion tools it is used with, runs the self-check, schedules the weekly review where
it can, and tells you what it did and what it skipped.

Without Claude, the same install is one command (see [Install](#install) for what it touches):

```bash
python3 install.py --all
```

## What is in it

| Piece | What it does | When it runs |
|---|---|---|
| `selfcheck.py` | Tests the setup itself: every hook points at a file that exists and can be run, connectors connect, language servers start, the skill list fits its budget, plugin hooks can start, the other scripts pass their own tests. A passing run commits the setup files to a local git history, so there is always a known-good state to go back to. | In the background, once a changed setup has gone ten minutes unchecked. Wakes Claude only on a failure. |
| `tests_on_change.py` | Runs a project's tests when its code changed, with the network denied (this machine's own localhost stays open). Tests already failing are named once and then left alone; a newly failing test wakes Claude after failing twice in a row. | End of each turn, in projects you register. |
| `reuse_check.py` | Flags code the session copied from elsewhere in the repository (also with names changed) and new functions that redo what an existing one does. `--report <repo>` gives a repository's share of repeated code. | End of each turn, on the files the session edited. |
| `waste_report.py` | Measures where tokens and disk go: tokens by project, model and kind of session, the share used by long sessions, transcripts and stale worktrees on disk, skills and connectors that cost tokens every session and were never used, plugins whose hooks cannot start. Reads only. | By hand, or weekly. About a minute. |
| `activity.py` | One line per thing the checks did, and a summary of the last days. | Written by the checks; read by hand. |
| `hooks/precompact-keep.sh` | When a session compacts, tells the summary what to keep (your corrections, decisions, exact paths and errors, what is next) and where the full history is. | Only at compaction. |
| `statusline.sh` | Model, context in tokens, usage limit, cost, folder, branch. Warns to start fresh past 300k tokens. | Always. |
| `agents/goldfish-diff.md` | A read-only reviewer on Sonnet that gets only the changed files and the requirement, never the author's reasoning. | When Claude reviews a finished change. |
| `rules.md` | Working rules for `CLAUDE.md`: reuse before writing, free checks before paid review, one cheap reviewer, a decision log, "unverified is not done", plain words first. | Read in every session. |
| `weekly-setup-review.md` | A prompt for a weekly scheduled task: runs the self-check and the waste report, compares with last week, gives at most three measured suggestions. Changes nothing. | Weekly, if you schedule it. |
| `hooks/egm-goldfish-nudge.sh`, `rules-egm.md` | When a plan of 30+ lines is written, asks for one fresh-eyes review before you are shown it. Installed only if you have the EGM plugin. | When a plan file is written. |
| Settings | Compaction at 400k tokens, subagents on Sonnet unless a task names a stronger model, desktop transcripts kept 90 days. | Always. |

## Install

Needs macOS, `python3`, `jq`, `git` and `zsh` (for the status line).

```bash
python3 install.py --dry-run
```

```bash
python3 install.py --all
```

```bash
python3 ~/.claude/selfcheck.py
```

`--all` also installs the companion tools listed under [Setting up the rest](#setting-up-the-rest), by
running each one's own install commands. They are other people's plugins and skills, and their hooks
and instructions run with your permissions, so look at that list first. Leave `--all` off to install
only topknot.

The installer never overwrites a setting you already have, adds each hook only once, and copies
anything it replaces to `~/.claude/backups/topknot-<time>/`. It puts the rules into
`~/.claude/CLAUDE.md` between two marker lines; delete that block to remove them. To try it without
touching your real setup: `python3 install.py --home /tmp/try`.

It also makes `~/.claude` a local git repository that tracks only the setup files (see
`gitignore.txt`). Never give that repository a remote: `settings.json` describes your machine and may
hold keys. Skip it with `--no-history`. If `~/.claude` is already a git repository or has its own
`.gitignore`, the installer leaves it alone and the self-check never commits to it.

To undo: copy the files in the backup folder back (your earlier `settings.json` and `CLAUDE.md` are
there if you had them). Otherwise remove from `~/.claude/settings.json` the hooks whose command names
one of the scripts above and any of the five settings you did not have, delete the marked block in
`CLAUDE.md`, and delete the copied files: the six `.py` scripts, `statusline.sh`,
`hooks/precompact-keep.sh`, `hooks/egm-goldfish-nudge.sh`, `agents/goldfish-diff.md`,
`tests_on_change.json`, and the `.git` folder and `.gitignore` if the installer made them.

## After installing

`python3 install.py --suggest` tells you which of these are still open.

1. **Register a project's tests** in `~/.claude/tests_on_change.json`, keyed by its repository. Or
   ask Claude to: the rules tell it how.
   ```json
   {"github.com/owner/repo": {"watch": ["src", "tests"], "command": ["pytest", "-q"]}}
   ```
   For other test runners add `"extensions"` and a `"failed"` pattern; `"network": true` lets the
   tests reach the network. The top of `tests_on_change.py` has the details.
2. **Schedule the weekly review**: ask Claude to create a weekly scheduled task from
   `weekly-setup-review.md`. Here it runs as a scheduled task of the Claude desktop app; other ways of
   scheduling were not tried.
3. **Run the waste report once** (`python3 ~/.claude/waste_report.py`) to see where your own tokens go
   before changing anything else.

## Setting up the rest

```bash
python3 install.py --suggest
```

This changes nothing. It looks at what you already have and lists what else is worth setting up, in
order, with the exact commands: the companion tools below, registering a project's tests, scheduling
the weekly review, and saving a first waste report. The installer prints the same list when it finishes.

The companion tools belong to other people. `install.py --all` installs the missing ones by running
the same commands this list shows; a tool whose installer program you lack (`npm`, `brew`, `uv`) is
skipped and named. Plain `install.py` installs none of them. Either way, once a tool is there the
installer adds the rule that goes with it (for EGM, also the plan-review hook).

| Tool | Where from | Why |
|---|---|---|
| pyright-lsp, typescript-lsp | `anthropics/claude-plugins-official` | Live type errors, a free check. Keep `typescript` at version 6. |
| ponytail | `DietrichGebert/ponytail` | Pushes for the smallest solution that works. Decides how much to build. |
| EGM (Elephant-Goldfish) | `google/elephant-goldfish-model` | Fresh-eyes review of plans and designs. |
| superpowers | Anthropic's built-in plugin directory | Process skills for multi-file work. The added rule skips them for questions and one-file edits. |
| codebase-design | `mattpocock/skills` | Deep modules, small interfaces. Loads when code is being restructured. |
| ast-grep | Homebrew | Search by code shape instead of text. |
| graphify | `graphifyy` on PyPI | A queryable graph of a large codebase. |

The plugin and skill commands were run in an empty home folder on 2026-11-27 with Claude Code
2.1.319 and worked. The `npm`, `brew` and `uv` lines were not re-run; `--suggest` says which is which
for each tool. One thing that test caught: on a fresh install the official plugin repository is not
known under its name until you add it, which is why the list adds it first.

Personal choices that the installer leaves alone: the main model, the effort level, and which skills
are hidden from the skill list (`skillOverrides` in `settings.json`).

## What was measured (one person's usage)

- Sessions whose context passed 150k tokens processed over 90% of all tokens. A long session re-reads
  itself on every call, which is why the status line warns and why compaction is set.
- Replaying 30 days of sessions against a 400k compaction limit gave an estimated 30% lower
  main-session cost (range 16 to 39%). A 300k limit saved only one point more.
- A session at 334k tokens compacted to 20k and carried on at about 61k. Compaction already does what
  a "fresh session with a handoff" would, so nothing more was built for that.
- A general-purpose subagent started at about 70k tokens before reading anything, with many connectors
  loaded. Hence one small named reviewer instead.
- A plugin whose hook program was never installed failed silently at every prompt for 39 days. The
  self-check now tests that every enabled plugin's hooks can start.
- Two skills were measured with and without on planted mistakes: one found no more than the model
  alone and cost 9 to 15% more per review, so it was removed; the other took a reviewer from 34 of 51
  to 51 of 51 and stayed. Measure a skill before keeping it.

## Tried and dropped

- Routing work to cheaper models by difficulty: hooks cannot switch models, and the owner's rule was
  no loss in quality. Only unnamed subagents default to Sonnet.
- Token "savers" that show the model less, usage monitors (the waste report covers it), hooks that
  try to activate skills on every prompt (they add tokens to every prompt, with no evidence of gain),
  memory plugins (a decision log and grep over old transcripts did the job for free).
- A "what to keep" section in `CLAUDE.md` for compaction: it would cost tokens on every call. The
  PreCompact hook costs nothing until a session compacts.
- A weekly system background job: macOS blocked it, so the weekly run lives in a scheduled task.

## Credits

`agents/goldfish-diff.md` adapts the review rubric of the egm-lite skill in
[google/elephant-goldfish-model](https://github.com/google/elephant-goldfish-model) (Apache-2.0). The
name is a nod to [ponytail](https://github.com/DietrichGebert/ponytail). Topknot is not affiliated
with either, or with Anthropic.

## Limits

- macOS only. The test hook's network block uses `sandbox-exec`, and the status line is written for zsh.
- Tested by installing into an empty home folder and into one with existing settings, and by running
  each script's own tests there. Hooks firing inside a live session were seen on the author's machine
  only.
- The settings names (`autoCompactWindow`, `asyncRewake`, the subagent model variables) are those of
  Claude Code 2.1.319. If a later version renames one, the self-check will not know.
- The copy check misses rewrites that use different operations, files changed through shell commands,
  and copies already committed.
- The reuse and test hooks never block a session. A crash goes to `~/.claude/state/hook-errors.log`,
  which the self-check reports.

## Good to know

- `skillOverrides` hides your own skills and commands only. To hide a plugin's skills, disable the plugin.
- A `CLAUDE.md` in your home folder (not in `~/.claude`) loads into every session started under it.
  The self-check flags one.
- Settings, hooks, plugins and skills load when a session starts. Check a change in a new session.
