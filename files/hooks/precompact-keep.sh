#!/bin/sh
# PreCompact hook: its stdout is added to the compaction instructions (exit 0), so every summary keeps what
# usually goes missing and says where the full history still is. Runs only when a session compacts.
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"  # hooks may start with a bare PATH
t=$(jq -r '.transcript_path // empty' 2>/dev/null)
echo "Always keep in the summary: preferences and corrections the user gave in chat (\"don't do X\", \"use Y\"); decisions made and what was rejected; exact file paths, commands, error messages and failing tests; what is done, what is in progress, and the next step."
[ -n "$t" ] && echo "End the summary with this line, unchanged: Full history before compaction: $t (search it with grep when a detail seems missing)."
exit 0
