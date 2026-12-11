# Headline snapshot (1-Dec-26, Kareem; Mizan sync guide, fix "headline numbers in data.json").
#
# Run after build.py, every monthly update:
#     python3 pipeline/build.py && python3 pipeline/snapshot.py
#
# What it does: serves this folder on localhost, opens index.html in a headless browser with the live Google Sheets
# loaded, calls the page's own mtHeadline() (computeInvestor + hmModel, the same code the pages run) and writes the
# result into data.json as "headline". Then it runs bundle.py so preview.html carries it too.
# One calculation, no copy in Python: data.json and the pages give the same values by construction.
#
# The Investor page reads its CAC sheet inputs from headline.inputs (frozen at this moment), so investors and Mizan
# see the same figures until the next monthly build. The Control page warns if the snapshot is missing or the live
# CAC sheet has changed since.
#
# Needs: pip install playwright && playwright install chromium; internet access to docs.google.com.
# Options:
#   --cac-json FILE   use a saved copy of the CAC sheet ({"spend": {...}, "count": {...}, "creatorSpend": {...},
#                     "creatorCount": {...}}) instead of the live sheet (Google down, or offline testing)
#   --allow-missing   write the snapshot even if the CAC sheet did not load (CAC, LTV/CAC, payback left empty)
#   --live            (9-Dec-26, Kareem) write only headline.live: HeyMoon.ai live figures from the ROAS ladder (page function
#                     mtHeadlineLive). Everything else in data.json is left byte-for-byte as it was (checked before writing).
#                     Run weekly by .github/workflows/hm-live-weekly.yml; a monthly run (without --live) keeps headline.live.
#   --ladder-json F   use a saved ladder export (window.mtLadderExport()) instead of the live sheets (offline testing)
import argparse, asyncio, functools, http.server, json, os, subprocess, sys, threading

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def serve():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    h = functools.partial(Quiet, directory=ROOT)
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def take_live(port, ladder, wait_s):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        b = await p.chromium.launch(**({'executable_path': os.environ['MT_CHROME']} if os.environ.get('MT_CHROME') else {}))
        pg = await b.new_page(viewport={'width': 1440, 'height': 1000})
        errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        if ladder is not None:
            await pg.route('**/*', lambda r: r.abort() if not r.request.url.startswith('http://127.0.0.1') else r.continue_())
        await pg.goto(f'http://127.0.0.1:{port}/index.html')
        await pg.wait_for_function('typeof M !== "undefined" && M && typeof renderAll === "function"', timeout=30000)
        if ladder is not None:
            await pg.evaluate('x => { MT_HM_LIVE = mtBuildLive(x); }', ladder)
        else:
            try:
                await pg.wait_for_function('MT_HM_LIVE !== null', timeout=wait_s * 1000)
            except Exception:
                pass
        st = await pg.evaluate('JSON.stringify(MT_HM_LIVE ? { ok: MT_HM_LIVE.ok, err: MT_HM_LIVE.err || null } : null)')
        st = json.loads(st)
        h = json.loads(await pg.evaluate('JSON.stringify(mtHeadlineLive())')) if st and st['ok'] else None
        await b.close()
        return h, st, errs


def main_live(a):
    ladder = json.load(open(a.ladder_json)) if a.ladder_json else None
    srv = serve()
    try:
        h, st, errs = asyncio.run(take_live(srv.server_address[1], ladder, a.wait))
    finally:
        srv.shutdown()
    if errs:
        sys.exit('snapshot --live: page errors, nothing written: ' + '; '.join(errs[:3]))
    if not h:
        sys.exit('snapshot --live: live ladder not loaded (%s); nothing written' % ((st or {}).get('err') or 'timeout'))
    if a.ladder_json:
        h['source_detail'] = 'saved ladder export ' + os.path.basename(a.ladder_json) + ', not the live sheets'
    p = os.path.join(ROOT, 'data.json')
    raw0 = open(p).read(); d = json.loads(raw0)
    if h['month_end_as_of'] != d['meta']['latest_month']:
        sys.exit('snapshot --live: page month-end %s differs from data.json %s; nothing written' % (h['month_end_as_of'], d['meta']['latest_month']))
    if 'headline' not in d:
        sys.exit('snapshot --live: data.json has no month-end headline; run snapshot.py first; nothing written')
    before = json.loads(raw0); before['headline'].pop('live', None)
    d['headline']['live'] = h
    after = json.loads(json.dumps(d)); after['headline'].pop('live', None)
    if before != after:   # guard (agreed 9-Dec-26): the bot may change headline.live only
        sys.exit('snapshot --live: something other than headline.live would change; nothing written')
    with open(p, 'w') as f:
        json.dump(d, f, separators=(',', ':'))
    fl, br = h['flows'], h['brands']
    print('headline.live written: ladder %s, revenue to %s%s: HeyMoon.ai ARRR $%s, active %s, scaled %s, churn %s (L1 %s); %s brands changed vs month-end'
          % (h['ladder_read'], h['revenue_to'], ' (provisional)' if h['provisional'] else '', fl['arrr_usd'], br['active_brands'], br['scaled_brands'], br['churn_all'], br['l1_churn'],
             len((h.get('vs_month_end') or {}).get('brands_changed') or [])))
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'pipeline', 'bundle.py')], capture_output=True, text=True)
    print(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr.strip())
    sys.exit(r.returncode)


async def take(port, cac, wait_s):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        b = await p.chromium.launch(**({'executable_path': os.environ['MT_CHROME']} if os.environ.get('MT_CHROME') else {}))
        pg = await b.new_page(viewport={'width': 1440, 'height': 1000})
        errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        if cac is not None:   # saved copy: keep the browser off the network
            await pg.route('**/*', lambda r: r.abort() if not r.request.url.startswith('http://127.0.0.1') else r.continue_())
        await pg.goto(f'http://127.0.0.1:{port}/index.html')
        await pg.wait_for_function('typeof M !== "undefined" && M && typeof renderAll === "function"', timeout=30000)
        if cac is not None:
            await pg.evaluate('c => { MT_CAC_SHEET = Object.assign({ ok: true, count: {}, creatorSpend: {}, creatorCount: {} }, c); }', cac)
        else:
            try:
                await pg.wait_for_function('MT_CAC_SHEET !== null', timeout=wait_s * 1000)
            except Exception:
                pass
        h = await pg.evaluate('JSON.stringify(mtHeadline())')
        await b.close()
        return json.loads(h), errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cac-json')
    ap.add_argument('--allow-missing', action='store_true')
    ap.add_argument('--wait', type=int, default=60, help='seconds to wait for the live CAC sheet (or the ladder with --live)')
    ap.add_argument('--live', action='store_true')
    ap.add_argument('--ladder-json')
    a = ap.parse_args()
    if a.live:
        return main_live(a)
    cac = json.load(open(a.cac_json)) if a.cac_json else None
    srv = serve()
    try:
        h, errs = asyncio.run(take(srv.server_address[1], cac, a.wait))
    finally:
        srv.shutdown()
    if errs:
        sys.exit('snapshot: page errors, nothing written: ' + '; '.join(errs[:3]))
    if a.cac_json and h['sources']['cac_sheet'] == 'loaded':
        h['sources']['cac_sheet_detail'] = 'saved copy ' + os.path.basename(a.cac_json) + ', not the live sheet'
    if h['sources']['cac_sheet'] != 'loaded' and not a.allow_missing:
        sys.exit('snapshot: CAC sheet did not load (' + h['sources']['cac_sheet'] + '); nothing written. Retry, or use --cac-json / --allow-missing.')
    p = os.path.join(ROOT, 'data.json')
    d = json.load(open(p))
    if h['as_of'] != d['meta']['latest_month']:
        sys.exit('snapshot: page month %s differs from data.json %s; nothing written' % (h['as_of'], d['meta']['latest_month']))
    if isinstance(d.get('headline'), dict) and d['headline'].get('live'):
        h['live'] = d['headline']['live']   # keep the weekly live block (9-Dec-26)
    d['headline'] = h
    with open(p, 'w') as f:
        json.dump(d, f, separators=(',', ':'))
    inv = h['investor']; lm = inv['latest_month']; c = inv['churn']
    print('headline %s written: HeyMoon.ai ARRR $%s, ARPA $%s, LTV/CAC %s, churn %s (L1 %s), %s months of hm_monthly; CAC sheet %s'
          % (h['as_of'], lm['arrr_usd'], lm['arpa_usd'], lm['ltv_cac'], c['churn_all'], c['l1_churn'], len(h['hm_monthly']['months']), h['sources']['cac_sheet']))
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'pipeline', 'bundle.py')], capture_output=True, text=True)
    print(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr.strip())
    sys.exit(r.returncode)


if __name__ == '__main__':
    main()
