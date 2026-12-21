#!/usr/bin/env python3
"""Permanent Claude Code usage archive: ~/claude-usage-private/usage.db (never in the public repo, rows are never deleted).

Claude Code deletes its own old logs, so anything built only from them loses history. Run hourly by run_hourly.sh.
  archive.py             add new messages, then write archive.csv (day totals, public-safe: folder names only)
  archive.py --recover   once: restore hours that have gone from the logs, from this repo's own git history of usage.csv
  archive.py --private   print private JSON: cost per artifact and per iMac AI job
  archive.py --selftest  check the rules on a throwaway database
"""
import collections, csv, datetime as dt, glob, io, json, os, re, sqlite3, subprocess, sys, tempfile
from export_usage import PROJECTS, OUT, family, project_name
from pricing import calls as billed_calls, cost_usd, split_writes

PRIVATE = os.path.expanduser('~/claude-usage-private')
DB = os.path.join(PRIVATE, 'usage.db')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS msg(id TEXT PRIMARY KEY, session TEXT, hour TEXT, project TEXT, model TEXT, entry TEXT, sub INTEGER,
  inp INTEGER, cw5 INTEGER, cw1 INTEGER, cr INTEGER, out INTEGER, cost REAL);
CREATE TABLE IF NOT EXISTS recovered(hour TEXT, project TEXT, family TEXT, inp INTEGER, cw INTEGER, cr INTEGER, out INTEGER, req INTEGER, cost REAL,
  PRIMARY KEY(hour, project, family));
CREATE TABLE IF NOT EXISTS artifact(session TEXT, artifact TEXT, PRIMARY KEY(session, artifact));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE VIEW IF NOT EXISTS session_model AS SELECT session, model, project, entry, min(hour) first_hour, max(hour) last_hour, count(*) requests,
  sum(inp) inp, sum(cw5) cw5, sum(cw1) cw1, sum(cr) cr, sum(out) out, sum(cost) cost FROM msg GROUP BY session, model;
'''
ART = re.compile(r'claude\.ai/(?:code/)?artifacts?/([A-Za-z0-9_-]{16,40})')
PUBLISH = re.compile(r'(^Artifact$|publish_version|publish_files|edit_version|create_from_type)')


def connect(path=DB):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def add(db, root=PROJECTS):
    new = 0
    for path in sorted(glob.glob(os.path.join(root, '*', '**', '*.jsonl'), recursive=True), key=os.path.getmtime):
        parts = os.path.relpath(path, root).split(os.sep)
        proj, sess, sub = project_name(parts[0]), parts[1].replace('.jsonl', ''), int('/subagents/' in path)
        calls = set()
        with open(path, errors='ignore') as fh:
            for line in fh:
                if '"usage"' not in line and 'rtifact' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = d.get('message')
                if not isinstance(m, dict):
                    continue
                for c in m['content'] if isinstance(m.get('content'), list) else []:
                    if not isinstance(c, dict):
                        continue
                    if c.get('type') == 'tool_use' and PUBLISH.search(c.get('name') or '') and (c.get('input') or {}).get('action', 'publish') == 'publish':
                        calls.add(c.get('id'))
                    elif c.get('type') == 'tool_result' and c.get('tool_use_id') in calls and not c.get('is_error'):
                        hit = ART.search(json.dumps(c.get('content')))  # the first link in a publish result is the page published
                        if hit:
                            db.execute('INSERT OR IGNORE INTO artifact VALUES(?,?)', (sess, hit.group(1)))
                if not m.get('usage') or not d.get('timestamp') or (m.get('model') or '').startswith('<'):
                    continue
                hour = dt.datetime.fromisoformat(d['timestamp'].replace('Z', '+00:00')).astimezone().strftime('%Y-%m-%dT%H')
                for suffix, model, u in billed_calls(m):
                    # message id only: the same message can be logged under two request ids
                    key = (m.get('id') or d.get('uuid')) + suffix
                    i, o, cr = u.get('input_tokens') or 0, u.get('output_tokens') or 0, u.get('cache_read_input_tokens') or 0
                    c5, c1 = split_writes(u)
                    # a streamed message is logged several times: keep the fullest, and keep the session that logged it first
                    cur = db.execute('''INSERT INTO msg VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET out=excluded.out, inp=excluded.inp,
                      cw5=excluded.cw5, cw1=excluded.cw1, cr=excluded.cr, cost=excluded.cost WHERE excluded.out > msg.out''',
                                     (key, sess, hour, proj, model, d.get('entrypoint') or '', sub, i, c5, c1, cr, o, None))
                    new += cur.rowcount
    return new


def reprice(db):
    rows = db.execute('SELECT id, model, inp, out, cw5, cw1, cr, substr(hour,1,10) FROM msg').fetchall()
    db.executemany('UPDATE msg SET cost=? WHERE id=?', [(cost_usd(*r[1:]), r[0]) for r in rows])


def recover(db, revisions):
    """revisions: usage.csv texts, oldest first. Prices are as first exported (all writes at the 5-minute rate), so these rows are Estimated."""
    if db.execute("SELECT 1 FROM meta WHERE k='recovered'").fetchone():
        return 0
    cols = ('input_tokens', 'cache_write_tokens', 'cache_read_tokens', 'output_tokens', 'requests', 'cost_usd')
    best = {}
    for text in revisions:
        for r in csv.DictReader(io.StringIO(text)):
            k, v = (r['hour'], r['project'], r['model']), [float(r[c]) for c in cols]
            if k not in best or sum(v[:4]) > sum(best[k][:4]):
                best[k] = v
    # Only hours the logs have lost completely: the old feed counted some replies twice, so topping up part-hours would add those copies.
    have = {(h, p, family(m)) for h, p, m in db.execute('SELECT DISTINCT hour, project, model FROM msg')}
    n = 0
    for k, v in best.items():
        if k not in have and sum(v[:4]) > 0:
            db.execute('INSERT OR REPLACE INTO recovered VALUES(?,?,?,?,?,?,?,?,?)', (*k, *v))
            n += 1
    db.execute("INSERT INTO meta VALUES('recovered', ?)", (dt.datetime.now(dt.timezone.utc).isoformat(),))
    return n


def write_csv(db, path):
    """Day totals. Once over 60 KB (an issue holds 65,536 characters), older days are rolled into months."""
    q = '''SELECT substr(hour,1,10) d, project, replace(model,',','') m, 'Measured' c, sum(inp), sum(cw5), sum(cw1), sum(cr), sum(out), count(*), round(sum(cost),4),
             sum(cost IS NULL) FROM msg GROUP BY d, project, m
           UNION ALL SELECT substr(hour,1,10) d, project, family, 'Estimated', sum(inp), sum(cw), 0, sum(cr), sum(out), sum(req), round(sum(cost),4), 0
             FROM recovered GROUP BY d, project, family ORDER BY 1, 2, 3'''
    rows = db.execute(q).fetchall()
    head = ['day', 'project', 'model', 'confidence', 'input', 'cw5m', 'cw1h', 'cache_read', 'output', 'requests', 'cost_usd', 'unpriced']

    def text(rs):
        s = io.StringIO()
        w = csv.writer(s, lineterminator='\n')
        w.writerow(head)
        w.writerows([['' if x is None else x for x in r] for r in rs])
        return s.getvalue()
    out, keep = text(rows), 180
    while len(out) > 60_000 and keep >= 0:
        cut = (dt.date.today() - dt.timedelta(days=keep)).strftime('%Y-%m-01')
        month = {}
        for r in rows:
            if r[0] < cut:
                k = (r[0][:7] + '-01', *r[1:4])
                a = month.setdefault(k, [0] * 6 + [None, 0])
                for n, x in enumerate(r[4:]):
                    if x is not None:
                        a[n] = round((a[n] or 0) + x, 4)
        out, keep = text([(*k, *v) for k, v in sorted(month.items())] + [r for r in rows if r[0] >= cut]), keep - 30
    with open(path, 'w') as fh:
        fh.write(out)
    return len(rows)


def private(db):
    arts, jobs = collections.defaultdict(list), []
    n = dict(db.execute('SELECT session, count(*) FROM artifact GROUP BY session'))
    for s, a in db.execute('SELECT session, artifact FROM artifact'):
        for day, model, tok, cost in db.execute('SELECT substr(hour,1,10), model, sum(inp+cw5+cw1+cr+out), sum(cost) FROM msg WHERE session=? GROUP BY 1,2', (s,)):
            arts[a].append({'day': day, 'session': s[:8], 'model': model, 'tokens': round(tok / n[s]), 'usd': round((cost or 0) / n[s], 4), 'split': n[s]})
    for r in db.execute('''SELECT project, entry, model, count(DISTINCT session), count(DISTINCT substr(hour,1,10)), sum(inp+cw5+cw1+cr+out), round(sum(cost),2),
        min(hour), max(hour) FROM msg WHERE entry LIKE 'sdk%' GROUP BY project, entry, model ORDER BY 7 DESC'''):
        jobs.append(dict(zip(('project', 'entry', 'model', 'sessions', 'days', 'tokens', 'usd', 'first', 'last'), r)))
    return {'artifacts': arts, 'sdk_jobs': jobs}


def selftest():
    with tempfile.TemporaryDirectory() as t:
        root = os.path.join(t, 'p')
        os.makedirs(os.path.join(root, '-Users-baskersimac-x'))
        os.makedirs(os.path.join(root, '-Users-baskersimac-y'))

        def msg(i, out, ts='2026-12-01T10:00:00Z', model='claude-opus-5-5'):
            return json.dumps({'timestamp': ts, 'requestId': 'r' + i, 'entrypoint': 'cli', 'message': {'id': i, 'model': model, 'content': [], 'usage': {
                'input_tokens': 10, 'output_tokens': out, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 50,
                'cache_creation': {'ephemeral_1h_input_tokens': 40}}}}) + '\n'
        a, b = os.path.join(root, '-Users-baskersimac-x', 's1.jsonl'), os.path.join(root, '-Users-baskersimac-y', 's2.jsonl')
        pub = json.dumps({'message': {'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Artifact', 'input': {}}]}}) + '\n'
        res = json.dumps({'message': {'content': [{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'at https://claude.ai/artifact/QrJxtLuXYS4iDG38ftF4dY'}]}}) + '\n'
        open(a, 'w').write(msg('a', 5) + msg('a', 20) + pub + res)
        open(b, 'w').write(msg('a', 20) + msg('b', 7, model='claude-opus-9-9'))
        os.utime(a, (1, 1))
        db = connect(os.path.join(t, 'd', 'u.db'))
        add(db, root); add(db, root); reprice(db)
        got = db.execute('SELECT session, cw5, cw1, out, cost FROM msg ORDER BY id').fetchall()
        assert len(got) == 2, 'a message copied into a resumed session counts once'
        assert got[0][:4] == ('s1', 10, 40, 20) and abs(got[0][4] - (40 + 50 + 320 + 20 + 400) / 1e6) < 1e-12
        assert got[1][4] is None, 'unknown model stays unpriced'
        assert db.execute('SELECT * FROM artifact').fetchall() == [('s1', 'QrJxtLuXYS4iDG38ftF4dY')]
        os.remove(a); add(db, root)
        assert db.execute('SELECT count(*) FROM msg').fetchone()[0] == 2, 'a deleted log keeps its rows'
        h = 'hour,project,model,input_tokens,output_tokens,cache_write_tokens,cache_read_tokens,requests,cost_usd\n'
        assert recover(db, [h + '2026-09-01T10,x,opus,1,1,1,1,1,2.5\n', h]) == 1 and recover(db, [h]) == 0
        p = os.path.join(t, 'a.csv'); write_csv(db, p)
        rows = list(csv.DictReader(open(p)))
        assert [r['confidence'] for r in rows] == ['Estimated', 'Measured', 'Measured'] and rows[0]['cost_usd'] == '2.5'
    print('archive selftest ok')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest(); sys.exit()
    db = connect()
    if '--private' in sys.argv:
        print(json.dumps(private(db))); sys.exit()
    n = add(db); reprice(db)
    if '--recover' in sys.argv:
        revs = subprocess.run(['git', 'log', '--format=%H', '--reverse', '--', 'usage.csv'], cwd=OUT, capture_output=True, text=True).stdout.split()
        # one git process for every version, not one each
        blob = subprocess.run(['git', 'cat-file', '--batch'], cwd=OUT, input=''.join(f'{r}:usage.csv\n' for r in revs).encode(), capture_output=True).stdout
        texts, pos = [], 0
        while pos < len(blob):
            end = blob.index(b'\n', pos); size = int(blob[pos:end].split()[-1])
            texts.append(blob[end + 1:end + 1 + size].decode()); pos = end + 2 + size
        print('versions read', len(texts), 'hours recovered', recover(db, texts))
    db.commit()
    print('archive: added or updated', n, 'day rows', write_csv(db, os.path.join(OUT, 'archive.csv')))
