
# EGM (Elephant-Goldfish): start it yourself when it pays
A hook (`~/.claude/hooks/egm-goldfish-nudge.sh`) asks for one fresh-eyes review when a plan of 30+ lines is written (`docs/plan_*.md`, `docs/superpowers/plans/`, plan mode): run the egm:egm-implementation-readiness agent on Sonnet on it with only the file path, before asking for approval.
If the Skill tool refuses EGM skills, read the `SKILL.md` and follow it:
`root=$(jq -r '.plugins["egm@egm"][0].installPath' ~/.claude/plugins/installed_plugins.json)`, read `$root/docs/claude.md` once per session, then `$root/skills/<name>/SKILL.md`.
Say in one line which EGM skill you are starting and why. Stop wherever the choice is really the user's: requirements, trade-offs, alternatives, contested findings.

| Situation | Run |
|---|---|
| A change touches 2+ production code files, concurrency or a public API, or rests on outside behaviour not yet observed | `egm-lite` |
| A new feature adds a component, boundary or data model, or the user asks for a design or spec | `egm-brainstorm` → `egm-draft` → `egm-review` → `egm-resolve` |
| A design doc is about to be built from and has had no fresh-eyes review | `egm-review` |
| About to rely on a design doc or README whose code changed after it was written | `egm-drift-report` on those docs |

Do not run EGM for one-file edits, routine config, questions, or anything settled in a few lines. Do not re-review a plan the hook already covered. Spawn a stage's reviewers in parallel. Use the `goldfish-diff` agent for egm-lite's diff review.
