"""Export captured official page text into pending records and a lossless long CSV.

Input is a saved web-tool extract, NOT raw HTTP HTML. No network, DB or model.
Source page identifiers are not assumed to be CFCD food codes or local food IDs.
"""
from __future__ import annotations
import argparse,csv,hashlib,json,re
from decimal import Decimal
from pathlib import Path
from datetime import datetime,timezone

PAGE=re.compile(r'^(.+?) \((https://nlc\.chinanutri\.cn/fq/foodinfo/(\d+)\.html)\)\s*$',re.M)
GROUPS={'能量与相关成分','维生素','矿物质','脂肪酸'}

def amount(raw):
    if raw=='':return {'value':None,'unit':None,'value_status':'blank'}
    if raw in ('—','-'):return {'value':None,'unit':None,'value_status':'not_measured' if raw=='—' else 'unresolved_symbol'}
    if raw.lower()=='tr':return {'value':None,'unit':None,'value_status':'not_detected_as_declared'}
    if raw.lower()=='un':return {'value':None,'unit':None,'value_status':'not_calculable_as_declared'}
    m=re.fullmatch(r'(\d+(?:\.\d+)?)(%|g|mg|μg|ug|kJ|kcal)',raw)
    if not m:return {'value':None,'unit':None,'value_status':'unparsed'}
    # Keep source precision in a string, and kJ as kJ: no silent conversion.
    return {'value':m[1],'unit':m[2],'value_status':'zero' if Decimal(m[1])==0 else 'reported'}

def parse_capture(text, capture_file):
    starts=list(PAGE.finditer(text));out=[]
    if not starts:raise ValueError('No recognised official food detail page')
    for i,m in enumerate(starts):
        block=text[m.end():starts[i+1].start() if i+1<len(starts) else len(text)]
        lines=[(int(n),s) for n,s in re.findall(r'^L(\d+): ?(.*)$',block,re.M)]
        expected=re.search(r'Total lines: (\d+)',block)
        if not expected or [n for n,_ in lines]!=list(range(int(expected[1]))):
            raise ValueError('Incomplete/overlapping tool extract for page '+m[3])
        names=[s[2:].strip() for _,s in lines if s.startswith('# ')]
        if len(names)!=1:raise ValueError('Food identity heading missing or ambiguous')
        body='\n'.join(s for _,s in lines)
        if '营养成分（每100克）' not in body:raise ValueError('Unrecognised mass-basis declaration')
        rows=[];group=None
        for n,s in lines:
            if ' | ' not in s or s.startswith('类型 '):continue
            cols=[c.strip() for c in s.split('|')]
            if len(cols)==6 and cols[0] in GROUPS:
                group=cols[0];label,raw,rank,mean,level=cols[1:]
            elif len(cols)==5 and group:
                label,raw,rank,mean,level=cols
            else:raise ValueError('Unexpected table columns at '+m[3]+':'+str(n))
            if not label:raise ValueError('Missing component label')
            row={'component_group':group,'component_label_raw':label,'amount_raw':raw,
                 'rank_raw':rank,'peer_mean_raw':mean,'level_raw':level,
                 'source_locator':'L'+str(n),**amount(raw)}
            rows.append(row)
        if len(rows)<20 or len({x['component_label_raw'] for x in rows})!=len(rows):
            raise ValueError('Incomplete/duplicate component table')
        fiber=[r for r in rows if r['component_label_raw']=='总膳食纤维(Dietary fiber)']
        out.append({'source_record_id':m[3],'source_url':m[2],'food_name_raw':names[0],
                    'capture_file':capture_file,'capture_sha256':hashlib.sha256(text.encode()).hexdigest(),
                    'evidence_kind':'web_tool_structured_extract','raw_http_sha256':None,
                    'source_version':None,'basis_text':'营养成分（每100克）','basis_mass_g':'100',
                    'edible_basis':None,'review_status':'pending','activation_allowed':False,
                    'fiber_field_status':fiber[0]['value_status'] if fiber else 'not_listed',
                    'components':rows})
    return out

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--capture',action='append',required=True);p.add_argument('--out',required=True);a=p.parse_args(argv)
    records=[]
    for f in a.capture:records+=parse_capture(Path(f).read_text(encoding='utf-8'),Path(f).name)
    ids=[r['source_record_id'] for r in records]
    if len(ids)!=len(set(ids)):raise ValueError('Duplicate source page identity; review versions instead of overwriting')
    out=Path(a.out);out.mkdir(parents=True,exist_ok=False)
    (out/'records.json').write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf-8')
    header=['source_record_id','food_name_raw','source_url','basis_text','edible_basis','source_version','component_group','component_label_raw','amount_raw','value','unit','value_status','rank_raw','peer_mean_raw','source_locator','review_status','evidence_kind','capture_sha256']
    with (out/'components.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=header);w.writeheader()
        for r in records:
            for c in r['components']:
                obj={**r,**c};w.writerow({k:obj.get(k) for k in header})
    manifest={'captured_at_utc':datetime.now(timezone.utc).isoformat(),'records':len(records),'components':sum(len(r['components']) for r in records),
              'source_record_ids':ids,'database_writes':False,'model_calls':0,'activation_allowed':False,
              'scope':'six detail pages, not full database; transformed tool extracts, not raw HTML',
              'fiber_fields':{r['source_record_id']:r['fiber_field_status'] for r in records},
              'artifacts':{f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in out.iterdir() if f.is_file()}}
    (out/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(manifest,ensure_ascii=False))
    return 0
if __name__=='__main__':raise SystemExit(main())
