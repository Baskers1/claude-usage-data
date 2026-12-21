#!/usr/bin/env python3
"""Independent check: compare the archive with ccusage (a separate open-source tool reading the same logs). Target: within 2%.
Only days whose logs still exist can be compared.

Known difference: Claude Code sometimes logs one reply twice (same message id and same token counts, the second copy with no request id).
The archive counts it once. ccusage counts most of these copies again. This script measures the copies in the logs and shows the
comparison before and after adding them back; the pass mark applies to the second. Run: python3 check_ccusage.py
"""
import collections, datetime as dt, glob, json, os, sqlite3, subprocess, sys
from pricing import cost_usd, split_writes

env = {**os.environ, 'CCUSAGE_TELEMETRY_DISABLED': '1'}
raw = subprocess.run(['npx', '--yes', 'ccusage@20.1.4', 'claude', 'daily', '--json', '--breakdown', '--timezone', 'Europe/London'],
                     capture_output=True, text=True, env=env, cwd='/tmp').stdout
A, B = collections.defaultdict(lambda: [0] * 5), collections.defaultdict(lambda: [0] * 5)
for d in json.loads(raw)['daily']:
    for m in d['modelBreakdowns']:
        for n, k in enumerate(('inputTokens', 'cacheCreationTokens', 'cacheReadTokens', 'outputTokens', 'cost')):
            A[(d['date'], m['modelName'])][n] += m.get(k) or 0
db = sqlite3.connect(os.path.expanduser('~/claude-usage-private/usage.db'))
for r in db.execute('SELECT substr(hour,1,10), model, sum(inp), sum(cw5+cw1), sum(cr), sum(out), sum(cost) FROM msg GROUP BY 1,2'):
    B[(r[0], r[1])] = [x or 0 for x in r[2:]]
days = {k[0] for k in A}
B = {k: v for k, v in B.items() if k[0] in days}
C = collections.defaultdict(lambda: [0] * 5)  # the second copies
seen = {}
for p in glob.glob(os.path.expanduser('~/.claude/projects/**/*.jsonl'), recursive=True):
    for line in open(p, errors='ignore'):
        if '"usage"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get('message')
        if isinstance(m, dict) and m.get('usage') and d.get('timestamp') and m.get('id') and not (m.get('model') or '').startswith('<'):
            seen.setdefault(m['id'], {}).setdefault(d.get('requestId'), (d['timestamp'], m['model'], m['usage']))
copies = 0
for v in seen.values():
    if len(v) > 1 and None in v:
        t, model, u = v[None]
        day = dt.datetime.fromisoformat(t.replace('Z', '+00:00')).astimezone().strftime('%Y-%m-%d')
        i, o, r = (u.get(k) or 0 for k in ('input_tokens', 'output_tokens', 'cache_read_input_tokens'))
        w = split_writes(u)
        copies += 1
        for n, x in enumerate((i, sum(w), r, o, cost_usd(model, i, o, *w, r, day) or 0)):
            C[(day, model)][n] += x


def compare(title, B):
    print(title)
    fail = 0
    for n, k in enumerate(('input', 'cache write', 'cache read', 'output', 'cost USD')):
        x, y = sum(v[n] for v in A.values()), sum(v[n] for v in B.values())
        pct = (y - x) / x * 100 if x else 0
        fail += abs(pct) > 2
        print(f'  {k:12} ccusage {x:>16,.2f}  archive {y:>16,.2f}  difference {pct:+.3f}%')
    tot = lambda T, k: sum(T[k][:4]) if k in T else 0
    keys = set(A) | set(B)
    bad = sorted((k, tot(A, k), tot(B, k)) for k in keys if abs(tot(A, k) - tot(B, k)) > 0.02 * max(1, tot(A, k)))
    print('  day and model pairs:', len(keys), '- more than 2% apart:', len(bad))
    for b in bad[:12]:
        print('    ', *b)
    return not fail


compare('As counted', B)
D = {k: [x + y for x, y in zip(B.get(k, [0] * 5), C.get(k, [0] * 5))] for k in set(B) | set(C)}
ok = compare(f'With the {copies} logged-twice copies added back', D)
print('PASS (totals)' if ok else 'FAIL')
sys.exit(not ok)
