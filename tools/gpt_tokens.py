#!/usr/bin/env python3
"""Count GPT (OpenAI Codex) tokens across every Codex session on this Mac -> data/gpt_tokens.json.

Reads the live store, the ~/bin/gpt cage runs and both archives, including the rollouts Codex has
compressed (rollout-*.jsonl.zst): the first version read plain .jsonl only, so a session dropped out
of the count the day Codex compressed it.

A session is counted once, by its id; when two copies exist the one with the larger running total
wins. It is counted by its OWN usage: a forked or review thread starts from its parent's running
total, and that part already counts in the parent. Each call lands on its own Toronto day.
Only totals and days are written, never content."""
import collections, datetime, glob, json, os, re, shutil, subprocess, sys, zoneinfo

PROJ = re.compile(rb'Projects/([A-Za-z0-9_.-]{2,40})')
NAME = re.compile(r'rollout-(\d{4}-\d{2}-\d{2})T[\d-]{8}-(.+?)\.jsonl(\.zst)?$')
TZ = zoneinfo.ZoneInfo('America/Toronto')
KEYS = ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens', 'total_tokens')
OUT = 'data/gpt_tokens.json'


def roots():
    h = os.path.expanduser
    return [h('~/.codex/sessions'), *glob.glob(h('~/.gpt-cage/runs/*/home/sessions')),
            h('~/gpt-archive/raw'), h('~/codex-archive/raw')]


def rollouts(dirs):
    for d in dirs:
        for dp, _, names in os.walk(d):
            for n in names:
                if NAME.match(n): yield os.path.join(dp, n)


def lines(path):
    if not path.endswith('.zst'):
        with open(path, 'rb') as fh: yield from fh
        return
    try:
        from compression import zstd  # Python 3.14+
    except ImportError:
        exe = shutil.which('zstd') or '/opt/homebrew/bin/zstd'
        pr = subprocess.Popen([exe, '-dc', path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        yield from pr.stdout
        if pr.wait(): raise OSError(f'zstd could not read {path}')
        return
    with zstd.open(path, 'rb') as fh: yield from fh


def day_of(ts):
    return datetime.datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone(TZ).date().isoformat()


def read(path):
    """One rollout -> its final running total, its own usage by kind and by day, and the projects it touched.
    `ok` is False when the file could not be read to the end; what was read before that still counts."""
    m = NAME.match(os.path.basename(path)); fday = m.group(1) if m else None
    prev = None; own = collections.Counter(); days = collections.Counter(); projs = set(); ok = True
    try:
        for line in lines(path):
            for p in PROJ.findall(line): projs.add(p.decode().rstrip('.'))
            if b'"total_token_usage"' not in line: continue
            try: o = json.loads(line)
            except Exception: continue
            info = (o.get('payload') or o).get('info') or {}
            tot = info.get('total_token_usage')
            if not tot: continue
            cur = {k: tot.get(k) or 0 for k in KEYS}
            if prev is not None:
                d = {k: cur[k] - prev[k] for k in KEYS}
            else:
                # First count of the thread. If the running total is already above this one call,
                # the difference was inherited from the parent thread and is not this thread's usage.
                last = info.get('last_token_usage')
                inherited = last is not None and cur['total_tokens'] > (last.get('total_tokens') or 0)
                d = {k: last.get(k) or 0 for k in KEYS} if inherited else cur
            prev = cur
            if d['total_tokens'] <= 0: continue
            for k in KEYS: own[k] += d[k]
            ts = o.get('timestamp')
            days[day_of(ts) if ts else fday or datetime.datetime.fromtimestamp(os.path.getmtime(path), TZ).date().isoformat()] += d['total_tokens']
    except (OSError, EOFError, ValueError) as e:
        ok = False
        print(f'gpt: {os.path.basename(path)} not read to the end ({type(e).__name__}: {e})', file=sys.stderr)
    return {'final': prev['total_tokens'] if prev else None, 'own': own, 'days': days, 'projs': projs, 'ok': ok}


def count(dirs, public=None):
    sess = {}; bad = 0
    for path in rollouts(dirs):
        r = read(path); bad += not r['ok']
        if r['final'] is None: continue
        sid = NAME.match(os.path.basename(path)).group(2)
        if sid not in sess or r['final'] > sess[sid]['final']: sess[sid] = r
    tot = collections.Counter(); by_day = collections.Counter(); per_proj = collections.Counter()
    for r in sess.values():
        tot.update(r['own']); by_day.update(r['days'])
        for p in r['projs']: per_proj[p] += r['own']['total_tokens'] / len(r['projs'])  # same even split as tools/tokens.py
    by_day = {d: v for d, v in sorted(by_day.items()) if v}
    return {'updated': datetime.datetime.now(TZ).strftime('%Y-%m-%d %H:%M'), 'total_tokens': tot['total_tokens'],
            'by_kind': {k: tot[k] for k in KEYS}, 'sessions': len(sess),
            'first': min(by_day) if by_day else None, 'last': max(by_day) if by_day else None, 'by_day': by_day,
            'top_projects': [{'project': p, 'tokens': int(t)} for p, t in per_proj.most_common()
                             if public is None or p in public]}, bad


def main(dirs=None, out_path=OUT):
    from public_data import PUBLIC_PROJECTS
    out, bad = count(roots() if dirs is None else dirs, PUBLIC_PROJECTS)
    try:
        with open(out_path) as fh: was = json.load(fh).get('total_tokens', 0)
    except (OSError, ValueError): was = 0
    if out['total_tokens'] < was and not os.environ.get('GPT_TOKENS_ALLOW_DROP'):
        # A lifetime counter must never fall. A missing archive root or an unreadable compressed file
        # gives a smaller, valid-looking total; keep the committed numbers instead of publishing it.
        print(f"gpt: counted {out['total_tokens']:,}, below the committed {was:,} ({bad} unreadable) - "
              f"keeping the committed numbers; set GPT_TOKENS_ALLOW_DROP=1 if the drop is real", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    with open(out_path, 'w') as fh:
        json.dump(out, fh, indent=1); fh.write('\n')
    print(f"gpt: {out['total_tokens']:,} tokens, {out['sessions']} sessions, {out['first']}..{out['last']}"
          + (f", {bad} file(s) not read to the end" if bad else ''))
    return 0


if __name__ == '__main__':
    main()  # exit 0 either way: a kept number must not stop the rest of the nightly publish
