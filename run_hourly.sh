#!/bin/bash
# Hourly: export Claude Code usage, push it to GitHub, and copy it into issue #1
# (the dashboard reads the issue: the GitHub connector doesn't pass file contents through).
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin
cd "$HOME/claude-usage-data" || exit 0
if /usr/bin/python3 export_usage.py; then s=ok; else s=FAILED; fi
echo "$(date -u +%FT%TZ) export $s" > status.txt
/usr/bin/python3 archive.py || echo "archive FAILED"  # permanent private archive + archive.csv (day totals)
{
  echo "Auto-updated every hour by the iMac (com.baskers.claude-usage). Read by the Claude Code token burn rate dashboard. Don't edit."
  echo
  echo "### status"; echo '```'; cat status.txt; echo '```'
  echo "### fx.csv"; echo '```csv'; cat fx.csv; echo '```'
  echo "### usage.csv"; echo '```csv'; cat usage.csv; echo '```'
  echo "### sessions.csv"; echo '```csv'; cat sessions.csv; echo '```'
} > feed.md
[ "$(wc -c < feed.md)" -gt 64000 ] && echo "$(date -u +%FT%TZ) export ok, feed too big for issue" > status.txt  # shortcut: issue body max 65,536 chars; trim DAYS if this ever shows
[ -f alert.conf ] && /usr/bin/python3 alerts.py || true  # iMessage + Mac notification once per item over £10
git add alerts.py .gitignore
git add usage.csv archive.csv archive.py pricing.py prices.csv sessions.csv fx.csv status.txt export_usage.py run_hourly.sh
git commit -q -m "usage $(date -u +%FT%TZ)" || true
git push -q origin HEAD:main
if gh issue view 1 --repo Baskers1/claude-usage-data >/dev/null 2>&1; then
  gh issue edit 1 --repo Baskers1/claude-usage-data --body-file feed.md >/dev/null
else
  gh issue create --repo Baskers1/claude-usage-data --title "Usage feed (auto-updated hourly)" --body-file feed.md >/dev/null
fi
# Issue #2 carries the all-time day totals: issue #1 is close to GitHub's 65,536-character limit.
{
  echo "Auto-updated every hour by the iMac. All-time Claude Code day totals from the permanent archive. Don't edit."
  echo
  echo "### archive.csv"; echo '```csv'; cat archive.csv; echo '```'
} > archive.md
if [ "$(gh issue view 2 --repo Baskers1/claude-usage-data --json title --jq .title 2>/dev/null)" = "Usage archive (auto-updated hourly)" ]; then
  gh issue edit 2 --repo Baskers1/claude-usage-data --body-file archive.md >/dev/null
fi
