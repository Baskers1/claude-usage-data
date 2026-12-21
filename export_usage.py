#!/usr/bin/env python3
"""Export Claude Code token usage from ~/.claude/projects to usage.csv + fx.csv.

Run hourly by launchd (com.baskers.claude-usage). `--selftest` checks the pricing maths.
Costs are API list prices (USD) per request; a Max plan isn't billed per token.
"""
import collections, csv, datetime as dt, glob, json, os, re, sys, urllib.request

HOME = os.path.expanduser('~')
PROJECTS = os.path.join(HOME, '.claude', 'projects')
OUT = os.path.dirname(os.path.abspath(__file__))
DAYS = 90

from pricing import calls, cost_usd, split_writes  # prices.csv holds the rates and their dates


def family(model):
    m = re.search(r'(fable|mythos|opus|sonnet|haiku)', (model or '').lower())
    return m.group(1) if m else 'other'  # an unpriced new version still shows under its own family


def project_name(folder):
    if 'scratch-workspaces' in folder:
        return 'cowork-scratch'
    if folder.startswith('-private-var'):
        return 'temp'
    prefix = '-Users-baskersimac'
    if not folder.startswith(prefix):
        return folder.strip('-') or 'other'
    rest = folder[len(prefix):]
    if rest.startswith('--'):
        return '.' + rest[2:]  # a dot-folder such as ~/.claude
    return rest[1:] or 'home'


def export():
    cut = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DAYS)
    seen, agg = set(), collections.defaultdict(lambda: [0, 0, 0, 0, 0, 0.0])
    for path in glob.glob(os.path.join(PROJECTS, '*', '**', '*.jsonl'), recursive=True):
        if os.path.getmtime(path) < cut.timestamp():
            continue
        proj = project_name(os.path.relpath(path, PROJECTS).split(os.sep)[0])
        with open(path, errors='ignore') as fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = d.get('message')
                if not isinstance(m, dict) or not m.get('usage') or not d.get('timestamp'):
                    continue
                model = m.get('model') or ''
                if model.startswith('<'):
                    continue
                t = dt.datetime.fromisoformat(d['timestamp'].replace('Z', '+00:00'))
                if t < cut:
                    continue
                for suffix, model, u in calls(m):
                    key = (m.get('id') or d.get('uuid'), suffix)  # not the request id: one message can be logged under two
                    if key in seen:
                        continue
                    seen.add(key)
                    i, o = u.get('input_tokens') or 0, u.get('output_tokens') or 0
                    cw, cr = u.get('cache_creation_input_tokens') or 0, u.get('cache_read_input_tokens') or 0
                    a = agg[(t.astimezone().strftime('%Y-%m-%dT%H'), proj, family(model))]
                    a[0] += i; a[1] += o; a[2] += cw; a[3] += cr; a[4] += 1
                    a[5] += cost_usd(model, i, o, *split_writes(u), cr, t.strftime('%Y-%m-%d')) or 0
    with open(os.path.join(OUT, 'usage.csv'), 'w', newline='') as fh:
        w = csv.writer(fh, lineterminator='\n')
        w.writerow(['hour', 'project', 'model', 'input_tokens', 'output_tokens', 'cache_write_tokens', 'cache_read_tokens', 'requests', 'cost_usd'])
        for (h, p, f), a in sorted(agg.items()):
            w.writerow([h, p, f, *a[:5], round(a[5], 4)])
    return len(agg)


SAFE = re.compile(r'[^A-Za-z0-9:_./-]')


def clean_label(names):
    """Command/skill names only, never prompt text (the repo is public)."""
    out = []
    for n in names:
        n = SAFE.sub('', n)[:40]
        if n and n not in out:
            out.append(n)
    return ' '.join(out[:2])


def clean_name(text):
    """Session name (your /rename title, else Claude Code's own short title), made CSV- and markdown-safe."""
    t = re.sub(r'[\r\n\t,"`|<>]+', ' ', text or '')
    return re.sub(r'\s+', ' ', t).strip()[:60]


def export_sessions():
    cut = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DAYS)
    seen, sess = set(), {}
    for path in glob.glob(os.path.join(PROJECTS, '*', '**', '*.jsonl'), recursive=True):
        if os.path.getmtime(path) < cut.timestamp():
            continue
        parts = os.path.relpath(path, PROJECTS).split(os.sep)
        sid = parts[1].replace('.jsonl', '')
        sub = '/subagents/' in path
        s = sess.setdefault(sid, {'project': project_name(parts[0]), 'start': None, 'names': [], 'title': '', 'custom': '', 'req': 0,
                                  'tokens': 0, 'cost': 0.0, 'fable': 0.0, 'sub': 0.0, 'by_model': collections.Counter()})
        with open(path, errors='ignore') as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get('type') == 'ai-title' and d.get('aiTitle'):
                    s['title'] = d['aiTitle']
                if d.get('type') == 'custom-title' and d.get('customTitle'):
                    s['custom'] = d['customTitle']
                m = d.get('message')
                if not isinstance(m, dict):
                    continue
                if d.get('type') == 'user' and not sub:
                    for n in re.findall(r'<command-name>/?([^<]+)</command-name>', json.dumps(m.get('content'))):
                        if n not in ('model', 'clear', 'exit', 'compact', 'resume', 'context', 'usage', 'cost'):
                            s['names'].append('/' + n)
                if d.get('type') == 'assistant' and isinstance(m.get('content'), list):
                    for c in m['content']:
                        if isinstance(c, dict) and c.get('type') == 'tool_use' and c.get('name') == 'Skill':
                            s['names'].append(str((c.get('input') or {}).get('skill', '')))
                if not m.get('usage') or not d.get('timestamp') or (m.get('model') or '').startswith('<'):
                    continue
                t = dt.datetime.fromisoformat(d['timestamp'].replace('Z', '+00:00'))
                if t < cut:
                    continue
                local = t.astimezone().strftime('%Y-%m-%dT%H:%M')
                s['start'] = min(s['start'] or local, local)
                for suffix, model, u in calls(m):
                    key = (m.get('id') or d.get('uuid'), suffix)  # not the request id: one message can be logged under two
                    if key in seen:
                        continue
                    seen.add(key)
                    i, o = u.get('input_tokens') or 0, u.get('output_tokens') or 0
                    cw, cr = u.get('cache_creation_input_tokens') or 0, u.get('cache_read_input_tokens') or 0
                    c = cost_usd(model, i, o, *split_writes(u), cr, t.strftime('%Y-%m-%d')) or 0
                    fam = family(model)
                    s['req'] += 1; s['tokens'] += i + o + cw + cr; s['cost'] += c; s['by_model'][fam] += c
                    if fam == 'fable':
                        s['fable'] += c
                    if sub:
                        s['sub'] += c
    rows = [(sid, s) for sid, s in sess.items() if s['start'] and s['cost'] >= 0.10]
    rows = sorted(rows, key=lambda r: r[1]['cost'], reverse=True)[:150]  # shortcut: top 150 by cost keeps the feed issue under its size limit
    with open(os.path.join(OUT, 'sessions.csv'), 'w', newline='') as fh:
        w = csv.writer(fh, lineterminator='\n')
        w.writerow(['session', 'start', 'project', 'name', 'label', 'main_model', 'requests', 'tokens', 'cost_usd', 'fable_usd', 'subagent_usd'])
        for sid, s in sorted(rows, key=lambda r: r[1]['start']):
            w.writerow([sid[:8], s['start'], s['project'], clean_name(s['custom'] or s['title']), clean_label(s['names']), s['by_model'].most_common(1)[0][0],
                        s['req'], s['tokens'], round(s['cost'], 4), round(s['fable'], 4), round(s['sub'], 4)])
    return len(rows)


def fx():
    try:
        with urllib.request.urlopen('https://api.frankfurter.dev/v1/latest?base=USD&symbols=GBP', timeout=20) as r:
            j = json.load(r)
        rate = float(j['rates']['GBP'])
        with open(os.path.join(OUT, 'fx.csv'), 'w') as fh:
            fh.write(f"date,usd_to_gbp\n{j['date']},{rate}\n")
    except Exception as e:  # keep the last fx.csv if the feed is down
        print('fx failed:', e, file=sys.stderr)


def selftest():
    import pricing; pricing.selftest()
    assert family('claude-sonnet-5-5') == 'sonnet' and family('x') == 'other' and family('claude-opus-9-9') == 'opus'
    assert project_name('-Users-baskersimac') == 'home'
    assert project_name('-Users-baskersimac--claude') == '.claude'
    assert project_name('-Users-baskersimac--claude-skills') == '.claude-skills'
    assert project_name('-Users-baskersimac-Obsidian-second-brain') == 'Obsidian-second-brain'
    assert project_name('-Users-baskersimac-Library-Application-Support-Claude-scratch-workspaces-x') == 'cowork-scratch'
    assert project_name('-private-var-folders-kz') == 'temp'
    assert clean_label(['/review', 'graphify', '/review', 'a,b"<x>', 'x y']) == '/review graphify'
    assert clean_label(['hello, world; rm -rf']) == 'helloworldrm-rf'
    assert clean_name('Fix, "menu"\nwatch `x`') == 'Fix menu watch x'
    assert clean_name(None) == ''
    print('selftest ok')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    else:
        print('rows', export())
        print('sessions', export_sessions())
        fx()
