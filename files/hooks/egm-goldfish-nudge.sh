#!/bin/bash
# PostToolUse(Write): when a plan doc is written, tell Claude to run one fresh-context
# EGM goldfish reviewer on it before showing it to the user. Once per file per session.
# Plans covered: docs/plan_*.md, superpowers docs/superpowers/plans/, plan mode ~/.claude/plans/.
# docs/designs/ is skipped on purpose: EGM's own /egm-review already reviewed those.
input=$(cat)
f=$(jq -r '.tool_input.file_path // empty' <<<"$input")
[[ "$f" =~ (/docs/plan_[^/]*|/docs/superpowers/plans/[^/]*|/\.claude/plans/[^/]*)\.md$ ]] || exit 0

# Short plans are not worth a review that takes minutes. Checked before the marker, so a plan
# that is later rewritten longer still gets reviewed.
# ponytail: plain line count; a plan grown by Edit (not Write) is not re-checked.
MIN_LINES=30
[ "$(jq -j '.tool_input.content // ""' <<<"$input" | wc -l)" -ge "$MIN_LINES" ] || exit 0

sid=$(jq -r '.session_id // "nosession"' <<<"$input")
mark="${TMPDIR:-/tmp}/egm-nudge-$sid-$(printf %s "$f" | shasum | cut -c1-12)"
[ -e "$mark" ] && exit 0
touch "$mark"

# One line in the activity log, in the shape ~/.claude/activity.py reads. Never allowed to fail the hook.
{ jq -cn --arg f "$f" '{at: (now | floor), event: "plan_review_nudge", file: $f}' \
    >> "${ACTIVITY_LOG:-$HOME/.claude/state/activity.log}"; } 2>/dev/null

jq -n --arg f "$f" '{hookSpecificOutput: {hookEventName: "PostToolUse", additionalContext: (
  "EGM goldfish check: you just wrote the plan " + $f + ". Before presenting it for approval, " +
  "spawn ONE reviewer: the egm:egm-implementation-readiness agent with model \"sonnet\". Give it ONLY " +
  "the file path and \"review this plan against the code it references\" - no conversation context and no " +
  "summary of your intent, so it reads the plan with fresh eyes. Fix what it confirms in the plan, list the " +
  "rest for the user. Skip this if the user said not to review.")}}'
