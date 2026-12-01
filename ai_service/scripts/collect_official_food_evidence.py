"""Bounded official-source evidence capture. Never imports or updates food databases.

Network is opt-in (--fetch); absent robots due to a transport/server error stops
that source. Public access is not a licence grant. Tables stay raw/pending.
"""
from __future__ import annotations
import argparse
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.robotparser import RobotFileParser

HOSTS = frozenset({'nlc.chinanutri.cn', 'www.chinanutri.cn', 'www.phsciencedata.cn'})
UA = 'NutriPro-SourceAudit/0.1 (bounded public-source evidence capture)'
MAX_BYTES = 2_000_000

def validate_url(url):
    p = urlparse(url)
    if p.scheme != 'https' or p.hostname not in HOSTS or p.username or p.password or p.port not in (None, 443):
        raise ValueError('Only allowlisted HTTPS official-source URLs are accepted')
    return url

class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

class EvidenceHTML(HTMLParser):
    """Capture visible table cells, retaining spans; not a nutrient decoder."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.links, self.title = [], [], []
        self.table = self.row = self.cell = None
        self.in_title = False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'title': self.in_title = True
        if tag == 'a' and a.get('href'): self.links.append(a['href'])
        if tag == 'table':
            if self.table is not None: raise ValueError('Nested tables require a reviewed parser')
            self.table = []
        elif tag == 'tr' and self.table is not None:
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell = {'tag': tag, 'text': '', 'rowspan': a.get('rowspan', '1'), 'colspan': a.get('colspan', '1')}
        elif tag == 'br' and self.cell is not None: self.cell['text'] += '\n'
    def handle_data(self, data):
        if self.in_title: self.title.append(data)
        if self.cell is not None: self.cell['text'] += data
    def handle_endtag(self, tag):
        if tag == 'title': self.in_title = False
        if tag in ('td', 'th') and self.cell is not None:
            self.cell['text'] = self.cell['text'].strip()
            self.row.append(self.cell); self.cell = None
        elif tag == 'tr' and self.row is not None:
            self.table.append(self.row); self.row = None
        elif tag == 'table' and self.table is not None:
            self.tables.append(self.table); self.table = None

def parse_html(body):
    # Honour HTML-declared encoding; unknown/undecodable input is an explicit error.
    match = re.search(br'charset\s*=\s*["\x27]?([A-Za-z0-9_-]+)', body[:8192], re.I)
    encoding = match.group(1).decode('ascii') if match else 'utf-8'
    text = body.decode(encoding, errors='strict')
    p = EvidenceHTML(); p.feed(text); p.close()
    if p.table is not None or p.row is not None or p.cell is not None:
        raise ValueError('Unclosed table structure')
    return {'title': ''.join(p.title).strip(), 'tables': p.tables, 'links': p.links,
            'encoding': encoding, 'review_status': 'pending', 'activation_allowed': False,
            'source_version': None, 'mass_basis': None, 'fiber_type': None,
            'notice': 'Raw web evidence only; no table semantics, edition, units or food identity inferred.'}

class Fetcher:
    def __init__(self, max_requests=7, interval=3.0, timeout=15):
        if not 1 <= max_requests <= 10 or interval < 3 or not 0 < timeout <= 30:
            raise ValueError('Bounds: requests 1..10, interval >=3s, timeout (0,30]s')
        self.maximum, self.interval, self.timeout = max_requests, interval, timeout
        self.count, self.last = 0, None
        self.opener = build_opener(SafeRedirect())
    def get(self, url):
        validate_url(url)
        if self.count >= self.maximum: raise RuntimeError('Request budget exhausted (robots included)')
        if self.last is not None: time.sleep(max(0, self.interval - (time.monotonic()-self.last)))
        self.count += 1; self.last = time.monotonic()
        try:
            response = self.opener.open(Request(url, headers={'User-Agent': UA}), timeout=self.timeout)
        except HTTPError as exc:
            response = exc
        with response:
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES: raise ValueError('Response exceeds capture limit')
            return response.code, dict(response.headers), body, response.url

def robots_policy(status, body, url):
    if status in (404, 410): return True, None, 'not_provided; not a reuse licence'
    if status != 200: return False, None, 'robots HTTP error; source paused'
    text = body.decode('utf-8-sig', errors='strict')
    if '<html' in text.lower() or not re.search(r'^\s*user-agent\s*:', text, re.I | re.M):
        return False, None, 'robots response not a recognised policy; source paused'
    p = RobotFileParser(); p.parse(text.splitlines())
    return p.can_fetch(UA, url), p.crawl_delay(UA) or p.crawl_delay('*'), 'robots evaluated; reuse terms still require review'

def save_raw(out, url, status, headers, body, final_url, role):
    sha = hashlib.sha256(body).hexdigest()
    filename = sha + '.raw'
    target = out / filename
    if not target.exists(): target.write_bytes(body)
    return {'url': url, 'final_url': final_url, 'role': role, 'http_status': status,
            'retrieved_at_utc': datetime.now(timezone.utc).isoformat(),
            'sha256': sha, 'raw_file': filename, 'bytes': len(body),
            'content_type': headers.get('Content-Type') or headers.get('content-type'),
            'etag': headers.get('ETag'), 'last_modified': headers.get('Last-Modified')}

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--url', action='append', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--fetch', action='store_true', help='Without this flag: dry run, no network')
    ap.add_argument('--max-requests', type=int, default=7)
    args = ap.parse_args(argv)
    for u in args.url: validate_url(u)
    fetcher = Fetcher(args.max_requests)
    if not args.fetch:
        print(json.dumps({'mode':'dry_run','urls':args.url,'max_requests':args.max_requests,
                          'database_writes':False,'automatic_activation':False}, ensure_ascii=False)); return 0
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    report = {'status':'in_progress','requests':0,'sources':[], 'database_writes':False,
              'review_status':'pending','activation_allowed':False,
              'licence_status':'not_established_by_public_access'}
    manifest = out / 'manifest.json'
    def checkpoint():
        report['requests'] = fetcher.count
        tmp = out / 'manifest.tmp'; tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8'); tmp.replace(manifest)
    checkpoint()
    policies = {}
    for url in args.url:
        entry = {'url':url,'status':'started'}; report['sources'].append(entry); checkpoint()
        try:
            origin = 'https://' + urlparse(url).netloc
            if origin not in policies:
                ru = origin+'/robots.txt'; status, headers, body, final = fetcher.get(ru)
                entry['robots_evidence'] = save_raw(out,ru,status,headers,body,final,'robots')
                # Cache response, not permission for one path; evaluate each target separately.
                policies[origin] = (status,body)
            allowed, delay, why = robots_policy(*policies[origin],url)
            entry['policy'] = why
            if not allowed:
                entry['status'] = 'blocked_by_policy'; checkpoint(); continue
            if delay: fetcher.interval = max(fetcher.interval,float(delay))
            status,headers,body,final = fetcher.get(url)
            entry['evidence'] = save_raw(out,url,status,headers,body,final,'public_page')
            if status != 200:
                entry['status']='http_failure'; checkpoint(); continue
            content_type = (headers.get('Content-Type') or headers.get('content-type') or '').lower()
            if 'html' not in content_type:
                entry['status']='captured_unparsed'; checkpoint(); continue
            parsed = parse_html(body)
            path = entry['evidence']['sha256']+'.parsed.json'
            (out/path).write_text(json.dumps(parsed,ensure_ascii=False,indent=2),encoding='utf-8')
            entry.update(status='captured_pending_review',parsed_file=path,table_count=len(parsed['tables']))
        except Exception as exc:
            entry.update(status='failed',error=type(exc).__name__+': '+str(exc))
        checkpoint()
    report['status'] = 'complete' if all(e['status'] in ('captured_pending_review','captured_unparsed') for e in report['sources']) else 'incomplete'
    checkpoint(); print(json.dumps({'status':report['status'],'requests':fetcher.count,'manifest':str(manifest)},ensure_ascii=False))
    return 0 if report['status']=='complete' else 2

if __name__ == '__main__': raise SystemExit(main())
