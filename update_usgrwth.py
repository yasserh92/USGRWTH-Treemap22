#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USGRWTH Treemap updater.

Holdings: Lunate page DOM + its JSON/network payloads. The cached basket is
retained unless a complete, independently validated 30-stock basket is found.
Logos: TradingView component DOM, with scrolling for lazy-loaded rows.
History: Yahoo Finance (official Reuters RIC where available), StockAnalysis
visible history table, and ADX official recent-trades table. No prices are
synthetically generated. Every update failure is recorded in update_log.json.
"""
from __future__ import annotations
import asyncio, json, math, re, sys, traceback, colorsys, argparse, time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / 'data.json'
LOG_FILE = ROOT / 'update_log.json'
LUNATE_URL = 'https://etfs.lunate.com/en/etf-detail/USGRWTH?section=holdings'
MARKETSCREENER_COMPONENTS = 'https://www.marketscreener.com/quote/etf/LUNATE-S-P-US-SHARIAH-GRO-167331036/components/'
MARKETSCREENER_QUOTES = 'https://www.marketscreener.com/quote/etf/LUNATE-S-P-US-SHARIAH-GRO-167331036/quotes/'
TRADINGVIEW_COMPONENTS = 'https://www.tradingview.com/symbols/SPX/components/'
STOCKANALYSIS_HISTORY = 'https://stockanalysis.com/quote/adx/USGRWTH/history/'
ADX_PROFILE = 'https://www.adx.ae/en/main-market/company-profile/usgrwth/overview'

ALIASES = {
 'AAPL': ['Apple'], 'NVDA': ['Nvidia'], 'MSFT': ['Microsoft'], 'AMZN': ['Amazon.com', 'Amazon'],
 'AVGO': ['Broadcom'], 'GOOGL': ['Alphabet Class A', 'Alphabet A', 'Alphabet Inc Class A', 'Alphabet Inc. Class A'],
 'META': ['Meta Platforms', 'Meta'], 'GOOG': ['Alphabet Class C', 'Alphabet C', 'Alphabet Inc Class C', 'Alphabet Inc. Class C'],
 'TSLA': ['Tesla'], 'LLY': ['Eli Lilly'], 'MU': ['Micron Technology', 'Micron'],
 'AMD': ['Advanced Micro Devices'], 'V': ['Visa'], 'XOM': ['ExxonMobil Holdings', 'ExxonMobil', 'Exxon Mobil'],
 'JNJ': ['Johnson & Johnson'], 'MA': ['Mastercard'], 'CSCO': ['Cisco Systems', 'Cisco'], 'ABBV': ['AbbVie'],
 'PLTR': ['Palantir Technologies', 'Palantir'], 'PG': ['Procter & Gamble'], 'CVX': ['Chevron'],
 'KO': ['Coca-Cola'], 'MRK': ['Merck & Co', 'Merck'], 'HD': ['Home Depot'], 'UNH': ['UnitedHealth Group'],
 'INTC': ['Intel'], 'RTX': ['RTX'], 'AMAT': ['Applied Materials'], 'LRCX': ['Lam Research'], 'ORCL': ['Oracle'],
 'CASH': ['Cash and Accruals', 'CASH']
}

MONTHS = {m.lower(): i for i,m in enumerate(['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'],1)}
UPDATE_INTERVAL_HOURS = 6


def parse_iso_utc(value):
    if not value: return None
    try:
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).astimezone(timezone.utc)
    except Exception:
        return None


def update_is_fresh(data, hours=UPDATE_INTERVAL_HOURS):
    # Throttle repeated attempts, including unsuccessful ones, while serving the cache.
    previous={}
    try:
        previous=json.loads(LOG_FILE.read_text(encoding='utf-8'))
    except Exception: pass
    stamp=parse_iso_utc(previous.get('finished_at') or previous.get('attempted_at'))
    if stamp is None:
        stamp=parse_iso_utc((data.get('meta') or {}).get('last_attempt_at'))
    if stamp is None: return False, None
    age=(datetime.now(timezone.utc)-stamp).total_seconds()/3600
    return age < hours, max(0.0,age)


def source_retry_allowed(key, cooldown_hours):
    # Avoid hammering endpoints known to block automated requests.
    try: prev=json.loads(LOG_FILE.read_text(encoding='utf-8'))
    except Exception: return True, None
    stamp=parse_iso_utc(prev.get(f'{key}_failure_at') or prev.get('finished_at') or prev.get('attempted_at'))
    if not stamp: return True, None
    age=(datetime.now(timezone.utc)-stamp).total_seconds()/3600
    blocked=False; reason=''
    if key=='yahoo':
        diag=prev.get('yahoo_diagnostics') or []
        blocked=bool(diag) and all('HTTP 404' in str(x) for x in diag)
        reason='previous Yahoo symbols all returned HTTP 404'
    elif key=='stockanalysis':
        diag=' '.join(map(str,prev.get('stockanalysis_diagnostics') or [])).lower()
        blocked=('just a moment' in diag or 'security verification' in diag or 'access denied' in diag)
        reason='previous StockAnalysis request was blocked by its security challenge'
    elif key=='marketscreener':
        diag=prev.get('marketscreener_quotes_diagnostics') or {}
        title=str(diag.get('title','')).lower(); state=str(diag.get('access_state','')).lower()
        blocked=('access denied' in title or state in ('login-wall','blocked','access-denied'))
        reason='previous MarketScreener request was access denied'
    if blocked and age<cooldown_hours:
        return False, f'{reason}; retry deferred for {cooldown_hours-age:.1f} more hours'
    return True, None


def logo_file_valid(holding):
    rel=holding.get('logo')
    if not rel: return False
    path=ROOT/rel
    try: return path.is_file() and path.stat().st_size>100
    except Exception: return False




def rebuild_adaptive_logos(holdings):
    """Create display-only logo assets; never add decorative strokes."""
    try:
        from logo_contrast import rebuild_adaptive_logos as _rebuild
        made=_rebuild(ROOT,holdings)
        print(f'[INFO] Adaptive logo assets ready: {made}/30')
    except Exception as exc:
        print(f'[WARN] Adaptive logo generation failed; existing assets preserved: {exc}')


def now_iso(): return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00','Z')
def num(v):
    try:
        if isinstance(v,str): v=v.replace(',','').replace('%','').strip()
        x=float(v)
        return x if math.isfinite(x) else None
    except Exception: return None

def load_data():
    if not DATA_FILE.exists(): raise FileNotFoundError('data.json is missing')
    return json.loads(DATA_FILE.read_text(encoding='utf-8'))

def save_json_atomic(path: Path, payload):
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    tmp.replace(path)

def parse_date_any(s):
    s=(s or '').strip()
    if not s: return None
    for fmt in ('%Y-%m-%d','%b %d, %Y','%b %d %Y','%d %b %Y','%B %d, %Y','%d %B %Y'):
        try: return datetime.strptime(s,fmt).strftime('%Y-%m-%d')
        except ValueError: pass
    return None

def find_weight(text, aliases):
    """Find an adjacent percent in a textual company row (either name-first or percent-first)."""
    line=re.sub(r'\s+',' ',str(text or '')).strip()
    for alias in aliases:
        # name ... weight, commonly found in visible text rows
        pat=re.compile(re.escape(alias)+r'[^\d%]{0,100}(\d{1,2}(?:\.\d{1,4})?)\s*%',re.I)
        m=pat.search(line)
        if m:
            val=num(m.group(1))
            if val is not None and 0 < val <= 50: return val
        # percent ... name, as sometimes returned by charts/accessibility labels
        pat=re.compile(r'(\d{1,2}(?:\.\d{1,4})?)\s*%[^\w]{0,32}'+re.escape(alias),re.I)
        m=pat.search(line)
        if m:
            val=num(m.group(1))
            if val is not None and 0 < val <= 50: return val
    return None

def match_ticker_from_name(text):
    """Resolve known fund constituent names without relying on table column order."""
    raw=str(text or '')
    upper=raw.upper()
    # Distinguish Alphabet share classes before generic Alphabet matching.
    if 'ALPHABET' in upper or 'GOOGLE' in upper:
        if re.search(r'(CLASS|CLS|SHARES?)\s*(C|2)\b|\bGOOG\b',upper): return 'GOOG'
        if re.search(r'(CLASS|CLS|SHARES?)\s*(A|1)\b|\bGOOGL\b',upper): return 'GOOGL'
    norm=normalize_name(raw)
    for tk, aliases in ALIASES.items():
        if tk=='CASH':
            if 'cashandaccrual' in norm or re.search(r'\bCASH\b',upper): return 'CASH'
            continue
        for alias in aliases:
            an=normalize_name(alias)
            if an and an in norm: return tk
    # Exact ticker token
    tokens=set(re.findall(r'\b[A-Z]{1,6}\b',upper))
    for tk in ALIASES:
        if tk in tokens: return tk
    return None

def parse_lunate_text(text):
    """Extract one percentage per known holding without flattening row boundaries.

    The Lunate page often renders a holding name and its percentage as separate
    DOM text nodes. This parser therefore locates each constituent name and
    reads the first percentage before the next constituent name.
    """
    raw=str(text or '')
    flat=re.sub(r'\s+',' ',raw)
    marker=re.search(r'Fund\s+Top\s+Holdings',flat,re.I)
    if marker:
        # Use the same offset against the original source as much as possible.
        raw_start=marker.start()
        # Re-find heading in raw text to preserve line breaks.
        raw_marker=re.search(r'Fund\s+Top\s+Holdings',raw,re.I)
        segment=raw[raw_marker.end():] if raw_marker else raw
    else:
        segment=raw
    stop=re.search(r'(?:Maturity\s+Breakdown|Credit\s+Ratings|Top\s+Issuers|Dividend\s+Purification)',segment,re.I)
    if stop: segment=segment[:stop.start()]

    # Collect all known company-name mentions. Prefer the longest alias when
    # two names overlap (for example, Amazon vs Amazon.com).
    mentions=[]
    alias_patterns=[]
    for ticker,aliases in ALIASES.items():
        for alias in aliases:
            alias_patterns.append((ticker,alias))
    alias_patterns.sort(key=lambda x:len(x[1]),reverse=True)
    for ticker,alias in alias_patterns:
        # Treat punctuation and typographic dashes as interchangeable separators.
        words=re.findall(r'[A-Za-z0-9]+',alias)
        if not words: continue
        pattern=r'(?<![A-Za-z0-9])'+r'[^A-Za-z0-9]*'.join(re.escape(w) for w in words)+r'(?![A-Za-z0-9])'
        for match in re.finditer(pattern,segment,re.I):
            mentions.append((match.start(),match.end(),ticker,alias))
    mentions.sort(key=lambda x:(x[0],-(x[1]-x[0])))
    unique=[]
    for item in mentions:
        if unique and item[0] < unique[-1][1]:
            # A longer alias at the same start wins; same-ticker overlap is ignored.
            if item[0]==unique[-1][0] and item[1]>unique[-1][1]:
                unique[-1]=item
            continue
        unique.append(item)

    found={}
    for i,(pos,end,ticker,alias) in enumerate(unique):
        next_pos=unique[i+1][0] if i+1<len(unique) else len(segment)
        # Standard Lunate rows put the company first and its weight afterwards.
        tail=segment[end:min(next_pos,end+180)]
        vals=re.findall(r'(?<![\d.])(\d{1,2}(?:\.\d{1,4})?)\s*%',tail)
        weight=num(vals[0]) if vals else None
        if weight is None:
            # Some responsive layouts put the percentage in the preceding cell.
            prev_pos=unique[i-1][1] if i else max(0,pos-80)
            prior=segment[prev_pos:pos]
            prior_vals=re.findall(r'(?<![\d.])(\d{1,2}(?:\.\d{1,4})?)\s*%',prior)
            if prior_vals: weight=num(prior_vals[-1])
        if weight is not None and 0<weight<=50:
            found[ticker]=round(weight,4)

    # Fallback for layouts where names are presented inside a single text chunk
    # and punctuation breaks the stricter alias boundary matcher.
    if len(found)<5:
        for ticker,aliases in ALIASES.items():
            if ticker in found: continue
            value=find_weight(segment,aliases)
            if value is not None: found[ticker]=value

    # The page has a separate characteristics date (for example, 30 Oct)
    # before the holdings section. Only use the date adjacent to Fund Top Holdings.
    asof=None
    segment_flat=re.sub(r'\s+',' ',segment)
    m=re.search(r'As\s+of\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+20\d{2}|[A-Za-z]{3,9}\s+\d{1,2},?\s+20\d{2})',segment_flat,re.I)
    if m: asof=parse_date_any(m.group(1))
    if not asof:
        all_dates=list(re.finditer(r'As\s+of\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+20\d{2}|[A-Za-z]{3,9}\s+\d{1,2},?\s+20\d{2})',flat,re.I))
        if all_dates: asof=parse_date_any(all_dates[-1].group(1))
    return found,asof

WEIGHT_KEYS=('weight','weighting','percentage','percent','allocation','pctofnav','weightinnav','holdingweight','portfolioweight','weightpercent','allocationpercent')
NAME_KEYS=('name','company','companyname','securityname','holdingname','issuer','description','assetname','security')
TICKER_KEYS=('ticker','symbol','ric','stocksymbol','securityticker','code')

def _weight_from_json_value(key, value):
    if isinstance(value,str) and '%' in value:
        x=num(value)
        return x if x is not None and 0<x<=50 else None
    x=num(value)
    if x is None or not (0<x<=50): return None
    k=re.sub(r'[^a-z]','',str(key).lower())
    if x<=1 and not any(z in k for z in ('percent','percentage','pct')):
        # APIs commonly encode allocation as a fraction (0.153 = 15.3%).
        x*=100
    return x if 0<x<=50 else None


def parse_lunate_json_asof(payloads):
    candidates=[]
    date_keys=('asof','as_of','asofdate','as_of_date','holdingsasof','holdings_as_of','updatedat','lastupdated','effective_date','effectivedate')
    def walk(obj):
        if isinstance(obj,dict):
            for k,v in obj.items():
                kk=re.sub(r'[^a-z]','',str(k).lower())
                if any(re.sub(r'[^a-z]','',x) in kk for x in date_keys) and isinstance(v,str):
                    d=parse_date_any(v[:32])
                    if d:candidates.append(d)
                walk(v)
        elif isinstance(obj,list):
            for x in obj:walk(x)
    for p in payloads:
        try:walk(p)
        except Exception:pass
    return max(candidates) if candidates else None

def not_older_asof(candidate, current):
    if not candidate:return False, 'source did not provide a verifiable holdings as-of date'
    today=datetime.now(timezone.utc).date().isoformat()
    if candidate>today:return False, f'source date {candidate} is in the future'
    if current and candidate<current:return False, f'source date {candidate} is older than saved holdings date {current}'
    return True, None

def parse_lunate_json(payloads):
    """Walk captured Lunate JSON payloads and detect objects with name/ticker + weight fields."""
    found={}
    def walk(obj):
        if isinstance(obj,dict):
            low={str(k).lower():v for k,v in obj.items()}
            ticker=None
            for k in TICKER_KEYS:
                v=low.get(k)
                if isinstance(v,str):
                    vv=v.upper().strip().split(':')[-1]
                    if vv in ALIASES: ticker=vv; break
            joined=' '.join(str(low.get(k,'')) for k in NAME_KEYS)
            if not ticker: ticker=match_ticker_from_name(joined)
            weight=None
            for key,value in obj.items():
                kk=re.sub(r'[^a-z]','',str(key).lower())
                if any(tag in kk for tag in WEIGHT_KEYS):
                    candidate=_weight_from_json_value(key,value)
                    if candidate is not None:
                        weight=candidate
                        # Prefer clearly explicit percentage fields.
                        if 'percent' in kk or 'pct' in kk: break
            if ticker and weight:
                # Resolve collisions conservatively: keep the later candidate only if plausible.
                found[ticker]=round(float(weight),4)
            for value in obj.values(): walk(value)
        elif isinstance(obj,list):
            for item in obj: walk(item)
    for payload in payloads:
        try: walk(payload)
        except Exception: pass
    return found

def parse_lunate_dom_rows(rows):
    found={}
    for row in rows or []:
        pieces=row.get('cells') or []
        txt=' '.join(str(x) for x in pieces)+' '+str(row.get('text') or '')
        tk=match_ticker_from_name(txt)
        if not tk: continue
        # Use the final percent cell in a row (the common Lunate holding layout).
        vals=re.findall(r'(?<![\d.])(\d{1,2}(?:\.\d{1,4})?)\s*%',txt)
        if vals:
            w=num(vals[-1])
            if w and 0<w<=50: found[tk]=w
    return found

def validate_weights(found, source):
    equities=[k for k in found if k!='CASH']
    total=sum(found.values())
    # Do not accept incomplete third-party tables as if they were the official basket.
    expected_count=30
    return len(equities)==expected_count and 97.0<=total<=102.5, len(equities), total

def normalize_name(s): return re.sub(r'[^a-z0-9]+','',str(s or '').lower())

def ticker_from_text(text):
    t=(text or '').upper()
    candidates=[
      ('APPLE','AAPL'),('NVIDIA','NVDA'),('MICROSOFT','MSFT'),('AMAZON','AMZN'),('BROADCOM','AVGO'),
      ('ALPHABET','GOOGL'),('GOOGLE','GOOGL'),('META PLATFORMS','META'),('TESLA','TSLA'),('ELI LILLY','LLY'),
      ('MICRON','MU'),('ADVANCED MICRO','AMD'),('VISA','V'),('EXXON','XOM'),('JOHNSON','JNJ'),('MASTERCARD','MA'),
      ('CISCO','CSCO'),('ABBVIE','ABBV'),('PALANTIR','PLTR'),('PROCTER','PG'),('CHEVRON','CVX'),('COCA-COLA','KO'),
      ('MERCK','MRK'),('HOME DEPOT','HD'),('UNITEDHEALTH','UNH'),('INTEL','INTC'),('RTX','RTX'),
      ('APPLIED MATERIALS','AMAT'),('LAM RESEARCH','LRCX'),('ORACLE','ORCL')]
    for name,tk in candidates:
        if name in t: return tk
    return None

async def goto(page,url,timeout=16000,wait_ms=500):
    try:
        await page.goto(url,wait_until='domcontentloaded',timeout=timeout)
        if wait_ms: await page.wait_for_timeout(wait_ms)
        return True
    except Exception as e:
        print(f'[WARN] Navigation failed: {url} :: {e}')
        return False

async def expand_holdings(page):
    # Lunate may initially show only a short list; expand visible "Show More" controls.
    for _ in range(3):
        try:
            loc=page.get_by_text(re.compile(r'^Show More$',re.I)).first
            if await loc.count():
                await loc.click(timeout=1800)
                await page.wait_for_timeout(500)
            else: break
        except Exception: break

async def _capture_json_response(response, bucket):
    try:
        url=response.url
        ctype=(response.headers or {}).get('content-type','').lower()
        if response.status>=400: return
        if 'json' not in ctype and not any(x in url.lower() for x in ('/api/','graphql','holding','portfolio')): return
        if any(x in url.lower() for x in ('analytics','googletag','segment','telemetry')): return
        payload=await response.json()
        bucket.append({'url':url,'payload':payload})
    except Exception: pass

async def extract_lunate_rows(page):
    try:
        return await page.locator('tr,[role="row"],[data-testid*="holding" i],[class*="holding" i],[class*="Holdings" i]').evaluate_all("""els => els.map(e => ({text:(e.innerText||e.textContent||'').trim(),cells:[...e.querySelectorAll(':scope > td, :scope > th')].map(x=>(x.innerText||x.textContent||'').trim()),attrs:[...e.attributes].map(a=>[a.name,a.value])})).filter(x=>x.text && x.text.length<500)""")
    except Exception: return []

async def _expand_lunate_sections(page):
    """Expand the actual holdings disclosure; stop as soon as the text stabilizes."""
    clicked=[]
    for _ in range(6):
        before=''
        try: before=await page.locator('body').inner_text(timeout=5000)
        except Exception: pass
        did_click=False
        # Playwright text locator bubbles the click to the real disclosure wrapper.
        try:
            locs=await page.get_by_text(re.compile(r'^Show More$',re.I)).all()
            for loc in locs[:4]:
                try:
                    if await loc.is_visible():
                        await loc.click(timeout=1800,force=True)
                        clicked.append('Show More')
                        did_click=True
                        await page.wait_for_timeout(350)
                except Exception: continue
        except Exception: pass
        # Fallback for controls implemented as a clickable div/span rather than a button.
        if not did_click:
            try:
                result=await page.evaluate(r"""() => {
                  const vis=e=>!!(e.offsetWidth||e.offsetHeight||e.getClientRects().length);
                  const els=[...document.querySelectorAll('body *')].filter(e=>vis(e) &&
                    (e.children.length===0) && /^show more$/i.test((e.innerText||e.textContent||'').trim()));
                  const targets=[];
                  for(const leaf of els){
                    let e=leaf;
                    for(let i=0;i<5 && e;i++,e=e.parentElement){
                      const st=getComputedStyle(e);
                      if(e.tagName==='BUTTON'||e.getAttribute('role')==='button'||e.tagName==='A'||
                         e.onclick||st.cursor==='pointer'){targets.push(e);break;}
                    }
                  }
                  [...new Set(targets)].forEach(e=>e.click());
                  return targets.length;
                }""")
                if result:
                    clicked.extend(['Show More']*int(result)); did_click=True
                    await page.wait_for_timeout(400)
            except Exception: pass
        after=''
        try: after=await page.locator('body').inner_text(timeout=5000)
        except Exception: pass
        if not did_click or after==before: break
    # One short scroll pass triggers deferred rows, without the old long 8-step loop.
    try:
        await page.evaluate('window.scrollTo(0, Math.min(document.body.scrollHeight, window.innerHeight*2))')
        await page.wait_for_timeout(250)
        await page.evaluate('window.scrollTo(0,0)')
    except Exception: pass
    return clicked

async def scrape_lunate(page):
    captured=[]
    def response_handler(resp):
        try: asyncio.create_task(_capture_json_response(resp,captured))
        except Exception: pass
    page.on('response',response_handler)
    if not await goto(page,LUNATE_URL,22000,wait_ms=800):
        try: page.remove_listener('response',response_handler)
        except Exception: pass
        return {},None,{'json_payloads':0,'dom_rows':0,'body_chars':0,'page_title':''}
    try:
        heading=page.get_by_text(re.compile(r'^Fund Top Holdings$',re.I)).first
        if await heading.count(): await heading.scroll_into_view_if_needed(timeout=5000)
    except Exception: pass
    clicked=await _expand_lunate_sections(page)
    await page.wait_for_timeout(1800)
    try: txt=await page.locator('body').inner_text(timeout=12000)
    except Exception: txt=''
    rows=await extract_lunate_rows(page)
    dom_found=parse_lunate_dom_rows(rows)
    text_found,asof=parse_lunate_text(txt)
    # Harvest API payloads discovered during navigation; inspect candidate resources as well.
    try:
        resources=await page.evaluate("""() => performance.getEntriesByType('resource').map(x=>x.name).filter(u=>/(api|graphql|holding|portfolio|fund|etf)/i.test(u)).slice(-150)""")
    except Exception: resources=[]
    # The old implementation fetched up to 150 resources sequentially (up to 25 min
    # at the configured timeout). Only inspect a few likely data endpoints in parallel.
    candidates=[]
    for url in resources:
        low=url.lower()
        if any(x['url']==url for x in captured): continue
        if not any(k in low for k in ('/api/','graphql','holding','portfolio','usgrwth','fund-detail','etf-detail','funddata')): continue
        if any(x in low for x in ('analytics','googletag','segment','telemetry','event')): continue
        if url not in candidates: candidates.append(url)
        if len(candidates)>=6: break
    async def fetch_candidate(url):
        try:
            r=await page.context.request.get(url,timeout=3500)
            if r.ok and 'json' in (r.headers.get('content-type','').lower()):
                return {'url':url,'payload':await r.json()}
        except Exception: return None
        return None
    if candidates:
        for item in await asyncio.gather(*(fetch_candidate(u) for u in candidates),return_exceptions=True):
            if isinstance(item,dict): captured.append(item)
    try: await asyncio.sleep(.05)
    except Exception: pass
    net_found=parse_lunate_json([x['payload'] for x in captured])
    if not asof: asof=parse_lunate_json_asof([x['payload'] for x in captured])
    # Prefer a complete validated source. Never let a 5-row DOM fragment
    # overwrite a complete 30-stock table parsed from visible text (or vice versa).
    candidates=[('DOM',dom_found),('visible-text',text_found),('JSON',net_found)]
    complete=[(name,values) for name,values in candidates if validate_weights(values,name)[0]]
    if complete:
        found=complete[0][1]
        chosen_source=complete[0][0]
    else:
        chosen_source,found=max(candidates,key=lambda item:len(item[1]))
    try: title=await page.title()
    except Exception: title=''
    diag={
        'json_payloads':len(captured),'json_tickers':sorted(net_found),
        'text_tickers':sorted(text_found),'dom_tickers':sorted(dom_found),
        'dom_rows':len(rows),'body_chars':len(txt),'page_title':title,
        'resource_candidates':len(resources),'show_more_controls_clicked':len(clicked),'selected_parse_source':chosen_source,
        'dom_row_samples':[re.sub(r'\s+',' ',x.get('text',''))[:150] for x in rows[:12]]
    }
    try: page.remove_listener('response',response_handler)
    except Exception: pass
    return found,asof,diag

async def scrape_marketscreener(page):
    if not await goto(page,MARKETSCREENER_COMPONENTS): return {},None
    try:
        rows=await page.locator('table tbody tr').evaluate_all("els => els.map(tr => ({text: tr.innerText, cells: [...tr.querySelectorAll('td')].map(td => td.innerText)}))")
    except Exception: rows=[]
    found={}
    for row in rows:
        txt=' '.join(row.get('cells') or []) or row.get('text','')
        ticker=ticker_from_text(txt)
        if not ticker: continue
        vals=re.findall(r'(?<![\d.])(\d{1,2}(?:\.\d{1,2})?)\s*%',txt)
        if vals:
            # Weight is the final percentage field in the component row.
            w=num(vals[-1])
            if w and w<=50: found[ticker]=w
    # The text parser is a fallback if the site renders a semantic table differently.
    if len(found)<25:
        try: txt=await page.locator('body').inner_text(timeout=8000)
        except Exception: txt=''
        for ticker,aliases in ALIASES.items():
            if ticker in found: continue
            w=find_weight(re.sub(r'\s+',' ',txt),aliases)
            if w is not None: found[ticker]=w
    return found,None

TV_EXCHANGES={
 'AAPL':'NASDAQ','NVDA':'NASDAQ','MSFT':'NASDAQ','AMZN':'NASDAQ','AVGO':'NASDAQ',
 'GOOGL':'NASDAQ','META':'NASDAQ','GOOG':'NASDAQ','TSLA':'NASDAQ','LLY':'NYSE',
 'MU':'NASDAQ','AMD':'NASDAQ','V':'NYSE','XOM':'NYSE','JNJ':'NYSE','MA':'NYSE',
 'CSCO':'NASDAQ','ABBV':'NYSE','PLTR':'NASDAQ','PG':'NYSE','CVX':'NYSE','KO':'NYSE',
 'MRK':'NYSE','HD':'NYSE','UNH':'NYSE','INTC':'NASDAQ','RTX':'NYSE','AMAT':'NASDAQ',
 'LRCX':'NASDAQ','ORCL':'NYSE'
}

async def scrape_tv_rows(page):
    result={}
    if not await goto(page,TRADINGVIEW_COMPONENTS,18000,wait_ms=500): return result
    previous=-1; stable=0
    # TradingView may place the components in an inner scroll viewport.
    for _ in range(14):
        try:
            count=await page.locator('img[src*="s3-symbol-logo.tradingview.com"],img[src*="symbol-logo"]').count()
            if count==previous: stable+=1
            else: stable=0
            if stable>=3 and count>=30: break
            previous=count
            await page.evaluate("""() => {
              const candidates=[...document.querySelectorAll('*')].filter(e=>{
                const st=getComputedStyle(e);
                return e.scrollHeight>e.clientHeight+200 && /(auto|scroll)/.test(st.overflowY);
              }).sort((a,b)=>(b.scrollHeight-b.clientHeight)-(a.scrollHeight-a.clientHeight));
              if(candidates.length){
                const e=candidates[0];
                e.scrollTop=Math.min(e.scrollHeight,e.scrollTop+Math.max(400,e.clientHeight*.8));
              }
              window.scrollBy(0,Math.max(500,window.innerHeight*.8));
            }""")
            await page.wait_for_timeout(550)
        except Exception: break
    try:
        rows=await page.locator('tr,[role="row"]').evaluate_all("els => els.map(r => ({text:(r.innerText||'').trim(),links:[...r.querySelectorAll('a')].map(a=>({href:a.href,text:(a.innerText||'').trim()})),imgs:[...r.querySelectorAll('img')].map(i=>i.currentSrc||i.src||i.dataset.src||'')})).filter(x=>x.imgs.length)")
    except Exception as e:
        print('[WARN] TradingView component rows could not be read:',e); rows=[]
    try:
        loose=await page.locator('img').evaluate_all("els => els.map(i => {const r=i.closest('tr,[role=\"row\"],[data-rowkey]') || i.parentElement?.parentElement?.parentElement; return {text:(r?.innerText||'')+' '+(i.alt||'')+' '+(i.title||''),links:[...(r?.querySelectorAll('a')||[])].map(a=>({href:a.href,text:a.innerText})),imgs:[i.currentSrc||i.src||i.dataset.src||'']};}).filter(x=>x.imgs.some(u=>u.includes('s3-symbol-logo.tradingview.com'))) ")
        rows.extend(loose)
    except Exception as e: print('[WARN] TradingView image DOM fallback:',e)
    for row in rows:
        links=row.get('links') or []; ticker=None
        for a in links:
            m=re.search(r'/symbols/(?:[A-Z0-9]+-)?([A-Z.]+)(?:/|\?|$)',a.get('href',''))
            if m:
                ticker=m.group(1).split('-')[-1]
                if ticker: break
        text=row.get('text','')
        if not ticker: ticker=match_ticker_from_name(text)
        imgs=[x for x in row.get('imgs',[]) if 's3-symbol-logo.tradingview.com' in x]
        if ticker and imgs: result[ticker]={'logo_url':imgs[0].replace('&amp;','&'),'row_text':text}
    return result

async def scrape_tv_individual_logos(page, tickers):
    """Fallback: visit each missing constituent's own TradingView symbol page."""
    result={}
    for ticker in tickers:
        exchange=TV_EXCHANGES.get(ticker)
        if not exchange: continue
        url=f'https://www.tradingview.com/symbols/{exchange}-{ticker}/'
        if not await goto(page,url,9000,wait_ms=350): continue
        try:
            try: await page.locator('img[src*="s3-symbol-logo.tradingview.com"]').first.wait_for(state='visible',timeout=2200)
            except Exception: pass
            imgs=await page.locator('img[src*="s3-symbol-logo.tradingview.com"]').evaluate_all(
                "els => els.map(i=>({src:i.currentSrc||i.src||i.dataset.src||'',alt:i.alt||'',title:i.title||'',parent:(i.parentElement?.innerText||'')})).filter(x=>x.src)")
        except Exception: imgs=[]
        if not imgs: continue
        # Prefer the logo associated with the ticker/company title, then the first symbol-logo asset.
        best=next((x for x in imgs if ticker.lower() in (x.get('alt','')+' '+x.get('title','')+' '+x.get('parent','')).lower()),imgs[0])
        result[ticker]={'logo_url':best['src'].replace('&amp;','&'),'row_text':best.get('parent','')}
    return result

def extract_logo_brand_color(body, content_type=''):
    # Prefer the dominant non-neutral fill in the source logo; fall back to the
    # curated initial brand color if the image format cannot be inspected.
    try:
        raw=body.decode('utf-8','ignore') if ('svg' in content_type or body[:100].lstrip().startswith(b'<svg') or b'<svg' in body[:300]) else ''
        colors=re.findall(r'#[0-9a-fA-F]{6}\b',raw)
        colors=[c.upper() for c in colors if c.upper() not in ('#FFFFFF','#000000','#F7F7F7','#111111','#222222')]
        if colors:
            return Counter(colors).most_common(1)[0][0]
    except Exception: pass
    return None

def safe_ext(url,content_type=''):
    path=urlparse(url).path.lower()
    for ext in ('.svg','.png','.webp','.jpg','.jpeg'):
        if path.endswith(ext): return ext
    if 'svg' in content_type: return '.svg'
    if 'png' in content_type: return '.png'
    if 'webp' in content_type: return '.webp'
    return '.img'

async def download_tv_logos(context, holdings, tvmap):
    count=0
    for h in holdings:
        tk=h.get('ticker')
        if tk=='CASH': continue
        existing=h.get('logo')
        if existing and (ROOT/existing).is_file() and (ROOT/existing).stat().st_size>100:
            continue
        match=tvmap.get(tk)
        if not match and tk in ('GOOG','GOOGL'):
            match=tvmap.get('GOOG') or tvmap.get('GOOGL')
        if not match: continue
        url=match.get('logo_url')
        if not url: continue
        try:
            response=await context.request.get(url,timeout=7000,headers={'Referer':'https://www.tradingview.com/'})
            if not response.ok: continue
            body=await response.body(); ctype=response.headers.get('content-type','')
            if len(body)<100 or len(body)>2_000_000 or not (ctype.startswith('image/') or url.lower().endswith('.svg')): continue
            ext=safe_ext(url,ctype); dest=ROOT/'logos'/f'{tk}{ext}'
            dest.write_bytes(body)
            h['logo']=f'logos/{tk}{ext}'
            h['logo_source']='TradingView S&P 500 components'
            detected=extract_logo_brand_color(body,ctype)
            if detected: h['brand_color']=detected
            count+=1
            # TradingView row text includes the exchange classification when available.
            if not h.get('sector'):
                h['sector']=''
        except Exception as e: print(f'[WARN] Logo {tk}: {e}')
    return count

async def fetch_yahoo_history(context):
    start=int(datetime(2022,6,1,tzinfo=timezone.utc).timestamp())
    end=int(datetime.now(timezone.utc).timestamp())+86400
    diagnostics=[]
    # CHUSSHG.AD is the Reuters RIC published in the ADX fund dealing information.
    for symbol in ('CHUSSHG.AD','USGRWTH.AD','CHUSSHG.AE','USGRWTH'):
        url=f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1={start}&period2={end}&interval=1d&events=div%2Csplits'
        try:
            r=await context.request.get(url,timeout=6500,headers={'User-Agent':'Mozilla/5.0'})
            if not r.ok:
                diagnostics.append(f'{symbol}: HTTP {r.status}')
                continue
            j=await r.json(); chart=j.get('chart') or {}; result=chart.get('result') or []
            if not result:
                err=chart.get('error')
                diagnostics.append(f'{symbol}: no chart result'+(f' ({err})' if err else ''))
                continue
            obj=result[0]; stamps=obj.get('timestamp') or []; q=((obj.get('indicators') or {}).get('quote') or [{}])[0]
            adj=((obj.get('indicators') or {}).get('adjclose') or [{}])[0].get('adjclose') or []
            points=[]
            for i,ts in enumerate(stamps):
                close=(q.get('close') or [None]*len(stamps))[i]
                if close is None: continue
                d=datetime.fromtimestamp(ts,timezone.utc).strftime('%Y-%m-%d')
                def at(k):
                    a=q.get(k) or []; return a[i] if i<len(a) else None
                points.append({'date':d,'close':round(float(close),5),'open':at('open'),'high':at('high'),'low':at('low'),'volume':at('volume'),'adjusted_close':adj[i] if i<len(adj) else None})
            if len(points)>=20: return points,f'Yahoo Finance chart — {symbol}',diagnostics
            diagnostics.append(f'{symbol}: returned only {len(points)} dated points; not accepted as a full history')
        except Exception as e:
            diagnostics.append(f'{symbol}: {type(e).__name__}: {e}')
    return [],None,diagnostics

def parse_stockanalysis_date(s):
    s=(s or '').strip()
    for fmt in ('%b %d, %Y','%b %d %Y','%Y-%m-%d','%B %d, %Y','%d %b %Y','%d %B %Y'):
        try:return datetime.strptime(s,fmt).strftime('%Y-%m-%d')
        except Exception: pass
    return None

def _parse_history_cells(cells):
    if not cells: return None
    date=parse_stockanalysis_date(str(cells[0])) or parse_date_any(str(cells[0]))
    if not date or len(cells)<5: return None
    vals=[num(x) for x in cells[1:]]
    # Date, Open, High, Low, Close, Adj Close, Change, Volume.
    close=vals[3] if len(vals)>=4 else None
    if close is None or close<=0: return None
    return {'date':date,'open':vals[0] if len(vals)>0 else None,'high':vals[1] if len(vals)>1 else None,
            'low':vals[2] if len(vals)>2 else None,'close':close,
            'adjusted_close':vals[4] if len(vals)>4 else None,
            'volume':int(vals[6]) if len(vals)>6 and vals[6] is not None else None}

async def _history_rows_from_page(page):
    # Try normal table rows, then every table (some builds omit tbody), then parsed visible text.
    for selector in ('table tbody tr','table tr'):
        try:
            rows=await page.locator(selector).evaluate_all("els => els.map(tr => [...tr.querySelectorAll('td,th')].map(td => (td.innerText||td.textContent||'').trim()))")
            pts=[]
            for cells in rows:
                p=_parse_history_cells(cells)
                if p: pts.append(p)
            if pts: return pts, len(rows), 'table'
        except Exception: pass
    try: body=await page.locator('body').inner_text(timeout=8000)
    except Exception: body=''
    pts=[]
    for line in body.splitlines():
        line=re.sub(r'\s+',' ',line).strip()
        m=re.match(r'^((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+20\d{2})\s+(.*)$',line,re.I)
        if not m: continue
        date=parse_stockanalysis_date(m.group(1))
        vals=re.findall(r'(?<![A-Za-z])[-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?',m.group(2))
        nums=[num(v) for v in vals]
        if date and len(nums)>=4 and nums[3] and nums[3]>0:
            pts.append({'date':date,'open':nums[0],'high':nums[1],'low':nums[2],'close':nums[3],
                        'adjusted_close':nums[4] if len(nums)>4 else None,'volume':int(nums[6]) if len(nums)>6 and nums[6] is not None else None})
    return pts,0,'body-text'

async def fetch_stockanalysis_history(page):
    out={}; diagnostics=[]
    for page_no in range(1,5):
        url=STOCKANALYSIS_HISTORY if page_no==1 else STOCKANALYSIS_HISTORY+f'?p={page_no}'
        if not await goto(page,url,14000,wait_ms=450):
            diagnostics.append(f'page {page_no}: navigation failed');break
        # Wait briefly for client hydration without depending on one CSS class.
        try: await page.wait_for_timeout(1200)
        except Exception: pass
        pts,row_count,method=await _history_rows_from_page(page)
        try: page_title=await page.title()
        except Exception: page_title=''
        try: page_body=await page.locator('body').inner_text(timeout=3000)
        except Exception: page_body=''
        page_hint=re.sub(r'\s+',' ',page_body)[:140]
        diagnostics.append(f'page {page_no}: {len(pts)} dated rows (DOM={row_count}, method={method}); title={page_title!r}; hint={page_hint!r}')
        if not pts: break
        before=len(out)
        for point in pts: out[point['date']]=point
        if len(out)==before: break
        # StockAnalysis exposes a 1 of N label; stop once the last page is reached.
        try:
            body=await page.locator('body').inner_text()
            m=re.search(r'\b(\d+)\s+of\s+(\d+)\b',body,re.I)
            if m and int(m.group(1))>=int(m.group(2)): break
        except Exception: pass
    return sorted(out.values(),key=lambda x:x['date']),diagnostics

async def fetch_adx_history(page):
    """Supplement recent sessions from ADX's own recent-trades table."""
    if not await goto(page,ADX_PROFILE,14000,wait_ms=500): return []
    try:
        rows=await page.locator('table tr').evaluate_all("els => els.map(tr => [...tr.querySelectorAll('td,th')].map(td => (td.innerText||td.textContent||'').trim()))")
    except Exception: rows=[]
    points=[]
    for cells in rows:
        if len(cells)<5: continue
        date=parse_date_any(cells[0])
        if not date: continue
        # ADX official table ordering: date, open, low, high, close, value, volume, trades.
        vals=[num(x) for x in cells[1:]]
        if len(vals)>=4 and vals[3] and vals[3]>0:
            points.append({'date':date,'open':vals[0],'low':vals[1],'high':vals[2],'close':vals[3],
                           'volume':int(vals[5]) if len(vals)>5 and vals[5] is not None else None})
    return points

async def fetch_marketscreener_history(page):
    """Read public recent quotes. This is a supplement, never a full history by itself."""
    diagnostics={'title':'','table_rows':0,'dates_found':0,'prices_found':0,'access_state':'unknown'}
    if not await goto(page,MARKETSCREENER_QUOTES,12000,wait_ms=350):
        diagnostics['access_state']='navigation-failed'
        return [],diagnostics
    try: diagnostics['title']=await page.title()
    except Exception: pass
    try: body=await page.locator('body').inner_text(timeout=9000)
    except Exception: body=''
    lowered=body.lower()
    if any(x in lowered for x in ('sign in to continue','log in to continue','create an account to continue','please sign in')):
        diagnostics['access_state']='login-wall'
        return [],diagnostics
    diagnostics['access_state']='public-page'
    try:
        rows=await page.locator('table tr').evaluate_all("els=>els.map(tr=>[...tr.querySelectorAll('th,td')].map(c=>(c.innerText||c.textContent||'').trim()))")
    except Exception: rows=[]
    diagnostics['table_rows']=len(rows)
    points={}
    # Layout A: one trading date per row.
    for cells in rows:
        if not cells: continue
        date=None; date_idx=None
        for i,cell in enumerate(cells):
            date=parse_date_any(cell) or parse_stockanalysis_date(cell)
            if date: date_idx=i; break
        if not date: continue
        numeric=[]
        for cell in cells[date_idx+1:]:
            value=num(re.sub(r'[^0-9.,-]','',cell).replace(',',''))
            if value is not None: numeric.append(value)
        if numeric:
            # Typical quote history rows list last/close first after the date.
            close=next((v for v in numeric if 0.1<=v<=1000),None)
            if close: points[date]={'date':date,'close':close}
    # Layout B: 5-day quote matrix: dates are columns and Last is a row.
    if len(points)<2:
        dates=[]
        for cells in rows:
            for cell in cells:
                dates.extend(re.findall(r'20\d{2}-\d{2}-\d{2}',cell))
        date_list=list(dict.fromkeys(dates))
        for cells in rows:
            if cells and re.search(r'^(last|close|closing price)$',cells[0].strip(),re.I):
                values=[]
                for cell in cells[1:]:
                    numbers=re.findall(r'(?<!\d)(\d+\.\d{2,4})(?!\d)',cell.replace(',',''))
                    if numbers: values.append(float(numbers[-1]))
                if len(values)>=len(date_list) and date_list:
                    for d,v in zip(date_list,values[-len(date_list):]):
                        if v>0: points[d]={'date':d,'close':v}
                    break
    # Visible text fallback, useful where the quote grid is not a semantic table.
    if len(points)<2:
        lines=[re.sub(r'\s+',' ',x).strip() for x in body.splitlines() if x.strip()]
        date_positions=[]
        for i,line in enumerate(lines):
            for d in re.findall(r'20\d{2}-\d{2}-\d{2}',line): date_positions.append((i,d))
        last_idx=next((i for i,line in enumerate(lines) if line.lower() in ('last','close','closing price')),None)
        if date_positions and last_idx is not None:
            nums=[]
            for line in lines[last_idx+1:last_idx+len(date_positions)+8]:
                m=re.search(r'(\d+\.\d{2,4})',line.replace(',',''))
                if m: nums.append(float(m.group(1)))
                if len(nums)>=len(date_positions): break
            for (_,d),v in zip(date_positions,nums):
                if v>0: points[d]={'date':d,'close':v}
    diagnostics['dates_found']=len(set(re.findall(r'20\d{2}-\d{2}-\d{2}',body)))
    diagnostics['prices_found']=len(points)
    return sorted(points.values(),key=lambda x:x['date']),diagnostics

async def main(force=False):
    data=load_data(); meta=data.setdefault('meta',{})
    original_content=json.dumps({'holdings':data.get('holdings',[]),'history':data.get('history',[])},sort_keys=True,ensure_ascii=False)
    fresh,age=update_is_fresh(data)
    if fresh and not force:
        print(json.dumps({'update_status':'cache-fresh','skipped':True,
                          'message':f"Local cache is fresh ({age:.2f}h old); no source downloads needed.",
                          'holdings_count':meta.get('holdings_count',0),
                          'history_points':meta.get('history_points',len(data.get('history',[]))),
                          'logos_available_total':sum(1 for h in data.get('holdings',[]) if h.get('ticker')!='CASH' and logo_file_valid(h))},ensure_ascii=False,indent=2))
        return 0
    meta['last_attempt_at']=now_iso()
    try: previous_report=json.loads(LOG_FILE.read_text(encoding='utf-8'))
    except Exception: previous_report={}
    report={'attempted_at':meta['last_attempt_at'],'holdings_source':None,'holdings_count':0,'history_source':None,'history_count':0,'logos_downloaded':0,'errors':[], 'skipped_sources':[], 'phase_seconds':{}}
    try:
        from playwright.async_api import async_playwright
    except Exception:
        meta['update_status']='offline-cache';meta['update_message']='Playwright غير مثبت. البيانات المحفوظة لم تتغير. شغّل run.bat لتثبيت المتطلبات.'
        save_json_atomic(DATA_FILE,data);save_json_atomic(LOG_FILE,report);return 2

    async with async_playwright() as p:
        browser=None
        try:
            browser=await p.chromium.launch(headless=True)
            context=await browser.new_context(user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36',locale='en-US',viewport={'width':1440,'height':1000})
            page=await context.new_page()
            page.set_default_navigation_timeout(18000)
            page.set_default_timeout(7000)

            # 1) Holdings: official Lunate first; never substitute incomplete data.
            phase=time.monotonic()
            try:
                found,asof,lunate_diag=await asyncio.wait_for(scrape_lunate(page),timeout=42)
            except asyncio.TimeoutError:
                found,asof,lunate_diag={},None,{'timeout_seconds':42,'selected_parse_source':'timeout'}
                report['errors'].append('Lunate extraction timed out after 42 seconds; cached holdings retained.')
            report['phase_seconds']['lunate']=round(time.monotonic()-phase,2)
            report['lunate_diagnostics']=lunate_diag
            valid,count,total=validate_weights(found,'Lunate')
            asof_ok,asof_reason=not_older_asof(asof,meta.get('holdings_as_of'))
            if valid and asof_ok:
                report['holdings_source']='Lunate official';report['holdings_count']=count
                report['holdings_as_of']=asof
            else:
                if not valid:
                    report['errors'].append(f'Lunate holdings failed validation: count={count}, total={total:.2f}%')
                if valid and not asof_ok:
                    report['errors'].append(f'Lunate basket rejected to prevent stale/undated update: {asof_reason}.')
                report['errors'].append('Cached holdings retained. An incomplete, older, or undated holdings snapshot is never allowed to replace the saved basket.')
                valid=False

            if valid:
                by={h['ticker']:h for h in data.get('holdings',[])}
                aliases_by_ticker={tk:aliases for tk,aliases in ALIASES.items()}
                refreshed=[]
                for tk,w in found.items():
                    h=dict(by.get(tk,{}))
                    if not h:
                        label=(aliases_by_ticker.get(tk) or [tk])[0]
                        h={'ticker':tk,'name':label,'short_name':label,'sector':'',
                           'yahoo':f'https://finance.yahoo.com/quote/{tk}/',
                           'tradingview':f'https://www.tradingview.com/symbols/{tk}/',
                           'description':'مكوّن ضمن المحفظة الاستثمارية للصندوق.'}
                    h['ticker']=tk;h['weight']=w
                    refreshed.append(h)
                # Lunate's top-holdings disclosure may list equities only; preserve the cached cash row.
                if 'CASH' not in found and by.get('CASH'):
                    residual=round(max(0.0,100.0-sum(float(v) for k,v in found.items() if k!='CASH')),4)
                    if 0.001 <= residual <= 1.5:
                        cash_row=dict(by['CASH']); cash_row['weight']=residual
                        refreshed.append(cash_row)
                data['holdings']=sorted(refreshed,key=lambda h:float(h.get('weight') or 0),reverse=True)
                if asof: meta['holdings_as_of']=asof
                meta['holdings_source']=report['holdings_source']
                meta['holdings_verified_at']=now_iso()
                meta['weights_sum']=round(sum(float(h.get('weight') or 0) for h in data['holdings']),2)
                meta['holdings_count']=sum(1 for h in data['holdings'] if h.get('ticker')!='CASH')
                meta['cash_included']=any(h.get('ticker')=='CASH' for h in data['holdings'])
                meta['data_quality']='live-validated'
            else:
                meta['data_quality']='cached-holdings-retained'

            # 2) Logos: use the complete local cache; do not revisit TradingView when all 30 exist.
            holdings_for_logos=data.get('holdings',[])
            missing_logo_tickers=[h['ticker'] for h in holdings_for_logos
                                  if h.get('ticker')!='CASH' and not logo_file_valid(h)]
            tvmap={}
            if not missing_logo_tickers:
                report['logos_skipped_cached']=30
                report['tradingview_component_matches']=0
                report['tradingview_individual_page_matches']=0
                report['tradingview_logo_matches']=0
            else:
                phase=time.monotonic()
                try:
                    tvmap=await asyncio.wait_for(scrape_tv_rows(page),timeout=22)
                except asyncio.TimeoutError:
                    report['errors'].append('TradingView components timed out; existing local logos retained.')
                report['phase_seconds']['tradingview_components']=round(time.monotonic()-phase,2)
                for h in holdings_for_logos:
                    if h.get('ticker') in tvmap and not h.get('sector'):
                        txt=tvmap[h['ticker']].get('row_text','')
                        for sector in ('Electronic technology','Technology services','Health technology','Retail trade','Consumer durables','Finance','Communications','Energy minerals','Health services'):
                            if sector.lower() in txt.lower(): h['sector']=sector;break
                missing_logo_tickers=[h['ticker'] for h in holdings_for_logos
                                      if h.get('ticker')!='CASH' and not logo_file_valid(h) and h.get('ticker') not in tvmap]
                if missing_logo_tickers:
                    try:
                        individual_map=await asyncio.wait_for(scrape_tv_individual_logos(page,missing_logo_tickers[:10]),timeout=24)
                        tvmap.update(individual_map)
                    except asyncio.TimeoutError:
                        report['errors'].append('Individual TradingView logo lookup hit its 24-second limit; remaining logos kept as ticker text.')
                report['tradingview_component_matches']=len(set(tvmap)-set())
                report['tradingview_individual_page_matches']=0
                report['tradingview_logo_matches']=len(tvmap)
                try:
                    report['logos_downloaded']=await asyncio.wait_for(download_tv_logos(context,holdings_for_logos,tvmap),timeout=18)
                except asyncio.TimeoutError:
                    report['errors'].append('Logo download phase timed out; already saved logo files were preserved.')
            rebuild_adaptive_logos(holdings_for_logos)
            available_logos=sum(1 for h in holdings_for_logos if h.get('ticker')!='CASH' and logo_file_valid(h))
            report['logos_available_total']=available_logos
            report['logos_missing']=[h.get('ticker') for h in holdings_for_logos if h.get('ticker')!='CASH' and not logo_file_valid(h)]
            if available_logos<30:
                report['errors'].append(f'Logos currently available for {available_logos}/30 holdings.')

            # 3) Price history: require a genuine multi-session dated series for a
            # full-history success; ADX/MarketScreener quote snapshots are supplements.
            full_history_sources=[]
            recent_history_sources=[]
            # Retry known blocked sources on a backoff schedule rather than every app launch.
            allowed,why=source_retry_allowed('yahoo',72)
            if allowed:
                phase=time.monotonic()
                try: yahoo_hist,yahoo_src,yahoo_diag=await asyncio.wait_for(fetch_yahoo_history(context),timeout=30)
                except asyncio.TimeoutError: yahoo_hist,yahoo_src,yahoo_diag=[],None,['Yahoo history timed out after 30 seconds']
                report['phase_seconds']['yahoo']=round(time.monotonic()-phase,2)
                report['yahoo_diagnostics']=yahoo_diag
                if len({x['date'] for x in yahoo_hist})>=20: full_history_sources.append((yahoo_hist,yahoo_src))
            else:
                report['yahoo_diagnostics']=previous_report.get('yahoo_diagnostics',[])
                if previous_report.get('yahoo_failure_at'): report['yahoo_failure_at']=previous_report['yahoo_failure_at']
                report['skipped_sources'].append({'source':'Yahoo Finance','reason':why})
            allowed,why=source_retry_allowed('stockanalysis',24)
            if allowed:
                phase=time.monotonic()
                try: sa_hist,sa_diag=await asyncio.wait_for(fetch_stockanalysis_history(page),timeout=24)
                except asyncio.TimeoutError: sa_hist,sa_diag=[],['StockAnalysis history timed out after 24 seconds']
                report['phase_seconds']['stockanalysis']=round(time.monotonic()-phase,2)
                report['stockanalysis_diagnostics']=sa_diag
                if len({x['date'] for x in sa_hist})>=20: full_history_sources.append((sa_hist,'StockAnalysis / S&P Global Market Intelligence'))
                elif sa_hist: recent_history_sources.append((sa_hist,'StockAnalysis (short extract)'))
            else:
                report['stockanalysis_diagnostics']=previous_report.get('stockanalysis_diagnostics',[])
                if previous_report.get('stockanalysis_failure_at'): report['stockanalysis_failure_at']=previous_report['stockanalysis_failure_at']
                report['skipped_sources'].append({'source':'StockAnalysis','reason':why})
            allowed,why=source_retry_allowed('marketscreener',24)
            if allowed:
                phase=time.monotonic()
                try: ms_hist,ms_diag=await asyncio.wait_for(fetch_marketscreener_history(page),timeout=16)
                except asyncio.TimeoutError: ms_hist,ms_diag=[],{'title':'Timeout','access_state':'timeout'}
                report['phase_seconds']['marketscreener']=round(time.monotonic()-phase,2)
                report['marketscreener_quotes_diagnostics']=ms_diag
                if ms_hist: recent_history_sources.append((ms_hist,'MarketScreener quotes (recent supplement)'))
            else:
                report['marketscreener_quotes_diagnostics']=previous_report.get('marketscreener_quotes_diagnostics',{})
                if previous_report.get('marketscreener_failure_at'): report['marketscreener_failure_at']=previous_report['marketscreener_failure_at']
                report['skipped_sources'].append({'source':'MarketScreener','reason':why})
            phase=time.monotonic()
            try: adx_hist=await asyncio.wait_for(fetch_adx_history(page),timeout=18)
            except asyncio.TimeoutError: adx_hist=[];report['errors'].append('ADX recent trades timed out after 18 seconds.')
            report['phase_seconds']['adx']=round(time.monotonic()-phase,2)
            report['adx_recent_trades_count']=len(adx_hist)
            if adx_hist: recent_history_sources.append((adx_hist,'ADX official recent trades (supplemental)'))
            else: report['errors'].append('ADX official recent-trades table returned no usable dated prices.')

            all_history_sources=full_history_sources+recent_history_sources
            if all_history_sources:
                prior={x['date']:x for x in data.get('history',[]) if x.get('date')}
                for source_points,source_name in all_history_sources:
                    for x in source_points:
                        old=prior.get(x['date'],{})
                        merged=dict(old)
                        for key,value in x.items():
                            if value is not None: merged[key]=value
                        prior[x['date']]=merged
                data['history']=sorted(prior.values(),key=lambda x:x['date'])
                full_names=[name for _,name in full_history_sources]
                recent_names=[name for _,name in recent_history_sources]
                if full_names:
                    meta['history_quality']='multi-session-source'
                    report['history_source']=' + '.join(full_names)
                else:
                    meta['history_quality']='recent-supplement-only'
                    report['history_source']=' + '.join(recent_names)+' (recent supplement; not full history)'
                source_label=' + '.join(full_names+recent_names)
                meta['history_source']=source_label
                report['history_full_sources']=full_names
                report['history_recent_sources']=recent_names
                meta['history_points']=len(data['history'])
                meta['history_start_date']=data['history'][0].get('date') if data['history'] else None
                meta['history_end_date']=data['history'][-1].get('date') if data['history'] else None
                meta['history_reaches_inception']=bool(data['history'] and data['history'][0].get('date','') <= '2022-07-15')
                # Only update the latest-quote fields when a source explicitly returned
                # the exact last trading date in the merged series. Older recent-trade
                # snippets must not be presented as confirmation of a newer cached quote.
                last_point=data['history'][-1] if data.get('history') else None
                latest_date=(last_point or {}).get('date')
                latest_sources=[]
                for source_points,source_name in all_history_sources:
                    if any(p.get('date')==latest_date for p in source_points):
                        latest_sources.append(source_name)
                if last_point and latest_sources:
                    meta['last_price']=last_point.get('close')
                    meta['last_price_date']=latest_date
                    meta['last_price_currency']='AED'
                    # Record only the sources that actually contained the latest date.
                    meta['last_price_source']=' + '.join(dict.fromkeys(latest_sources))
                    meta['last_price_verified_at']=now_iso()
                    report['latest_price_source']=meta['last_price_source']
                    report['latest_price_date']=latest_date
                    report['latest_price']=meta['last_price']
                    if len(data['history'])>=2:
                        prev_close=data['history'][-2].get('close')
                        last_close=last_point.get('close')
                        if prev_close and last_close:
                            meta['last_price_change_pct']=round((last_close/prev_close-1)*100,2)
                else:
                    report['latest_price_date']=meta.get('last_price_date')
                    report['latest_price_source']='cached quote; no source in this run confirmed the latest cached date'
                report['history_count']=sum(len({p['date'] for p in points}) for points,_ in all_history_sources)
                report['history_unique_new_dates']=len({p['date'] for points,_ in all_history_sources for p in points})
                report['history_series_source_count']=len(full_history_sources)
            else:
                report['errors'].append('No usable dated prices were returned; existing history preserved.')
                meta['history_quality']='cached-history-only'
                meta['history_reaches_inception']=bool(data.get('history') and sorted(data['history'],key=lambda x:x.get('date',''))[0].get('date','') <= '2022-07-15')

            history_is_adequate=bool(full_history_sources)

            # Update metadata and save even when one optional component failed.
            check_time=now_iso()
            meta['last_attempt_at']=check_time
            meta['last_checked_at']=check_time
            # A source verification timestamp advances only when a source has supplied
            # a complete dated holdings snapshot or a quote for the latest series date.
            if valid or report.get('latest_price_source') not in (None, 'cached quote; no source in this run confirmed the latest cached date'):
                meta['last_verified_at']=check_time
            # updated_at/content_updated_at move only when underlying holdings or price history changed.
            latest_content=json.dumps({'holdings':data.get('holdings',[]),'history':data.get('history',[])},sort_keys=True,ensure_ascii=False)
            if latest_content != original_content:
                meta['content_updated_at']=check_time
                meta['updated_at']=check_time
            if valid and history_is_adequate:
                meta['update_status']='live-success'
                meta['update_message']=f"نجح التحقق من أوزان الصندوق وجلب سلسلة أسعار متعددة الجلسات. الشعارات المتاحة: {available_logos}/30."
            else:
                meta['update_status']='live-partial'
                reasons=[]
                if not valid: reasons.append('تعذر التحقق من أوزان Lunate الكاملة؛ احتُفظ بالأوزان المحفوظة')
                if not history_is_adequate: reasons.append('لم يصل مصدر إلى 20 جلسة تاريخية جديدة؛ أضيفت الأسعار الحديثة كمكمل فقط إن توفرت')
                if available_logos<30: reasons.append(f'الشعارات المتاحة {available_logos}/30')
                meta['update_message']='تحديث جزئي: '+'؛ '.join(reasons)+'.'
            report['last_available_holdings_date']=meta.get('holdings_as_of')
            report['last_available_price_date']=meta.get('last_price_date')
            report['last_available_price']=meta.get('last_price')
            report['last_checked_at']=meta.get('last_checked_at')
            report['update_status']=meta['update_status']
            report['phase_seconds']['total']=round(sum(report.get('phase_seconds',{}).values()),2)
            report['finished_at']=now_iso()
            # Record the first failure time so cooldowns survive further cache-only runs.
            yahoo_diag=report.get('yahoo_diagnostics') or []
            if yahoo_diag and all('HTTP 404' in str(x) for x in yahoo_diag):
                report['yahoo_failure_at']=report.get('yahoo_failure_at') or report['finished_at']
            sa_diag=' '.join(map(str,report.get('stockanalysis_diagnostics') or [])).lower()
            if 'just a moment' in sa_diag or 'security verification' in sa_diag or 'access denied' in sa_diag:
                report['stockanalysis_failure_at']=report.get('stockanalysis_failure_at') or report['finished_at']
            ms_diag=report.get('marketscreener_quotes_diagnostics') or {}
            if 'access denied' in str(ms_diag.get('title','')).lower() or str(ms_diag.get('access_state','')).lower() in ('login-wall','blocked','access-denied'):
                report['marketscreener_failure_at']=report.get('marketscreener_failure_at') or report['finished_at']
            save_json_atomic(DATA_FILE,data);save_json_atomic(LOG_FILE,report)
            print(json.dumps(report,ensure_ascii=False,indent=2))
            # Exit code 0 means the core data pipeline passed; 2 means safe partial
            # update with cache retained, rather than falsely claiming success.
            return 0 if valid and history_is_adequate else 2
        except Exception as e:
            report['errors'].append(f'{type(e).__name__}: {e}')
            report['traceback']=traceback.format_exc(limit=5)
            meta['update_status']='live-partial';meta['update_message']='تعثر التحديث. احتفظ البرنامج بكل البيانات السابقة دون استبدالها.'
            meta['last_attempt_at']=now_iso()
            save_json_atomic(DATA_FILE,data);save_json_atomic(LOG_FILE,report)
            print(report['traceback'],file=sys.stderr)
            return 1
        finally:
            if browser:
                try: await browser.close()
                except Exception: pass

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='USGRWTH cached-first data updater')
    parser.add_argument('--force',action='store_true',help='bypass the six-hour cache freshness gate')
    args=parser.parse_args()
    try: raise SystemExit(asyncio.run(main(force=args.force)))
    except KeyboardInterrupt: raise SystemExit(130)
