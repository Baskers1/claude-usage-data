"""One price table for every Claude cost here: prices.csv (USD per million tokens).

Each row can have a start and end date (YYYY-MM-DD, end not included), so a price change is a new row and old usage keeps
its old price. Blank dates mean "no change known". `python3 pricing.py` runs the checks.
"""
import csv, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, 'prices.csv')) as fh:
    ROWS = list(csv.DictReader(fh))
KEYS = sorted({r['key'] for r in ROWS if not r['key'].endswith('-long')}, key=len, reverse=True)


def price_key(model):
    """Exact version only. An unknown newer version (opus-5-7) returns None, never an older version's price."""
    m = (model or '').lower().replace('.', '-').replace('_', '-')
    for k in KEYS:
        if re.search(r'(?<![a-z0-9])' + k + r'(?!-\d{1,2}(?!\d))(?!\d)', m):
            return k
    return None


def rates(key, day):
    for r in ROWS:
        if r['key'] == key and (not r['start'] or r['start'] <= day) and (not r['end'] or day < r['end']):
            return tuple(float(r[c]) for c in ('input', 'cw5m', 'cw1h', 'cache_read', 'output'))
    return None


def cost_usd(model, inp, out, cw5, cw1, cr, day='9999-12-31'):
    k = price_key(model)
    if not k:
        return None
    if k == 'haiku-5-5' and inp + cw5 + cw1 + cr > 100_000:
        k = 'haiku-5-5-long'
    p = rates(k, day)
    return None if p is None else (inp * p[0] + cw5 * p[1] + cw1 * p[2] + cr * p[3] + out * p[4]) / 1e6


def split_writes(usage):
    """(5-minute, 1-hour) cache-write tokens. Logs without the split count as 5-minute."""
    total = usage.get('cache_creation_input_tokens') or 0
    c = usage.get('cache_creation') or {}
    one = min(c.get('ephemeral_1h_input_tokens') or 0, total)
    return total - one, one


def calls(message):
    """Every billed call behind one logged message: [(suffix, model, usage)]. An advisor model's call is nested in
    usage.iterations and is not part of the message's own totals, so it is a call of its own."""
    u = message['usage']
    out = [('', message.get('model') or '', u)]
    for n, it in enumerate(u.get('iterations') or []):
        if isinstance(it, dict) and it.get('type') == 'advisor_message' and it.get('model'):
            out.append((f'|advisor{n}', it['model'], it))
    return out


def selftest():
    M = 10 ** 6
    assert price_key('claude-opus-5-5') == 'opus-5-5' and price_key('claude-opus-5') == 'opus-5'
    assert price_key('claude-opus-5-6') == 'opus-5-6' and price_key('claude-sonnet-5-6') == 'sonnet-5-6'
    assert price_key('claude-opus-5-7') is None, 'a new version must be Unpriced'
    assert price_key('claude-haiku-4-5-20251001') == 'haiku-4-5' and price_key('claude-opus-4.1') == 'opus-4-1'
    assert price_key('claude-sonnet-4-20250514') == 'sonnet-4' and price_key('claude-opus-5-5[1m]') == 'opus-5-5'
    assert price_key('deepseek-v4.1-flash:free') is None and cost_usd('mystery', 1, 1, 1, 1, 1) is None
    assert abs(cost_usd('claude-opus-5-5', M, M, M, M, M) - (4 + 20 + 5 + 8 + 0.2)) < 1e-9
    assert abs(cost_usd('claude-haiku-5-5', 50_000, 0, 0, 0, 0) - 0.005) < 1e-12
    assert abs(cost_usd('claude-haiku-5-5', 150_000, 0, 0, 0, 0) - 0.075) < 1e-12
    assert split_writes({'cache_creation_input_tokens': 10, 'cache_creation': {'ephemeral_1h_input_tokens': 7}}) == (3, 7)
    assert split_writes({'cache_creation_input_tokens': 10}) == (10, 0)
    adv = {'type': 'advisor_message', 'model': 'claude-opus-5-5', 'input_tokens': 9}
    assert [c[:2] for c in calls({'model': 'm', 'usage': {'iterations': [{'type': 'message'}, adv]}})] == [('', 'm'), ('|advisor1', 'claude-opus-5-5')]
    print('pricing selftest ok')


if __name__ == '__main__':
    selftest()
