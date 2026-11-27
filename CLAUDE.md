# topknot

This repository is a Claude Code setup that installs into the user's `~/.claude`. `README.md` says what each
piece does; `install.py` does the installing and has its own `--help`.

## When the user says "set it up"

"Set it up", "install this", "set everything up" and the like are the user's yes for every step below. Do them
in order without asking again. If a step fails, say so plainly, carry on with the steps that do not depend on
it, and never work around a refusal or a missing tool by other means.

1. Run `python3 install.py --all --dry-run` and read what it would do.
2. Run `python3 install.py --all`. It installs this setup and, by each one's own install commands, the
   companion tools that are missing (other people's plugins and skills; the list is `COMPANIONS` in
   `install.py`). It keeps every setting the user already has and backs up what it replaces.
3. Run `python3 ~/.claude/selfcheck.py`. If it fails on something this install added, fix it. If it fails on
   something that was there before, tell the user and leave it alone.
4. Weekly review: if you have a tool that creates scheduled tasks, create a weekly one (Monday morning) named
   `weekly-setup-review` whose prompt is the body of `weekly-setup-review.md`. If a task of that name already
   exists, leave it as it is. If you have no such tool, say so.
5. Save a first waste report:
   `mkdir -p ~/.claude/state && python3 ~/.claude/waste_report.py >> ~/.claude/state/waste-report.log 2>&1`,
   then tell the user its three most telling lines in plain words.
6. Report, verdict first and in plain words: what was installed, what was skipped and why (usually a missing
   `npm`, `brew` or `uv`), what the self-check said, and the two things left to the user: start a new session
   so the settings load, and say "register this project's tests" in a project with a fast test suite.

If the user wants only this setup and none of the companion tools, run `python3 install.py` instead of step 2.

Do not: change the user's model or effort level, give `~/.claude` a git remote, register a project's tests
unasked, or install anything that is not in `COMPANIONS`.

## Working on this repository itself

The files under `files/` are copies of the author's live setup: change them there, not here. `install.py`,
this file, `rules.md`, `rules-egm.md`, `weekly-setup-review.md`, `gitignore.txt` and `README.md` are edited
here. After a change run `python3 install.py --selftest`, and try an install with `--home` pointing at an
empty folder before saying it works.
