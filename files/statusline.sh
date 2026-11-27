#!/bin/zsh
# Claude Code status line: model · ctx% · 5h limit% · $cost · dir · branch
input=$(cat)
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"  # hooks may start with a bare PATH
J=jq
model=$(echo "$input" | $J -r '.model.display_name // empty')
used=$(echo "$input" | $J -r '.context_window.used_percentage // empty')
tok=$(echo "$input" | $J -r '.context_window.total_input_tokens // empty')
cost=$(echo "$input" | $J -r '.cost.total_cost_usd // empty')
lim=$(echo "$input" | $J -r '.rate_limits.five_hour.used_percentage // empty')
dir=$(echo "$input" | $J -r '.workspace.current_dir // .cwd // empty')

out=()
[ -n "$model" ] && out+=("$model")
# Context in tokens; past 300k every call re-reads that much, so a new task belongs in a fresh session
# (sessions past 150k processed 97% of all tokens; auto-compaction is at 400k)
if [ -n "$tok" ] && [ "${tok%.*}" -gt 0 ]; then
  ctx="ctx $(( ${tok%.*} / 1000 ))k"
  [ "${tok%.*}" -ge 300000 ] && ctx="$ctx ⚠ start fresh"
  out+=("$ctx")
elif [ -n "$used" ]; then
  out+=("ctx $(printf '%.0f' "$used")%")
fi
[ -n "$lim" ] && out+=("5h $(printf '%.0f' "$lim")%")
[ -n "$cost" ] && out+=("$(printf '$%.2f' "$cost")")
[ -n "$dir" ] && out+=("${dir:t}")
if [ -n "$dir" ]; then
  br=$(git -C "$dir" --no-optional-locks symbolic-ref --short HEAD 2>/dev/null)
  [ -n "$br" ] && out+=("$br")
fi
printf '%s' "${(j: · :)out}"
