"""Export a local article's narrow medical screening; never call models or write databases."""
import argparse
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.article_medical_review import review_medical_interpretation


def render_report(report):
    rows=[]
    for issue in report.get('findings',[]):
        rows.append('<tr><td>'+escape(str(issue['code']))+'</td><td>'+escape(issue['text'])+
                    '</td><td>'+escape(issue['reason'])+'</td><td>'+str(issue['article_start'])+'–'+str(issue['article_end'])+'</td></tr>')
    issues=report.get('source_issues',[])+report.get('reference_issues',[])
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>医学解释定向审阅 · 待审</title><style>body{font:16px/1.7 system-ui;max-width:1200px;margin:32px auto;padding:0 20px;color:#17212b;background:#f7f9fb}'
            'table{border-collapse:collapse;width:100%;background:white}td,th{border:1px solid #dce3e9;padding:12px;text-align:left;vertical-align:top;overflow-wrap:anywhere}code{overflow-wrap:anywhere}.note{padding:16px;background:#fff3d6}</style>'
            '<h1>医学解释定向审阅 · 待审</h1><p class="note">仅覆盖已配置主题的有限规则。未检出提示不代表全文医学审核通过，不能自动发布。</p>'
            '<p>稿件 SHA256：<code>'+escape(report.get('article_sha256','未配置'))+'</code></p>'
            '<p>定位粒度：句子及转折分句；表中为原文码点起止位置，JSON另含UTF-16坐标。</p>'
            '<h2>来源与引文冲突</h2><pre>'+escape(json.dumps(issues,ensure_ascii=False,indent=2))+'</pre>'
            '<h2>定向提示（'+str(len(rows))+'）</h2><table><thead><tr><th>规则</th><th>原句</th><th>复核原因</th><th>位置</th></tr></thead><tbody>'+
            ''.join(rows)+'</tbody></table></html>')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--article',type=Path,required=True)
    parser.add_argument('--evidence-result',type=Path,required=True,help='Saved pipeline result JSON; no network retrieval')
    parser.add_argument('--output-dir',type=Path,required=True)
    parser.add_argument('--topic',required=True)
    parser.add_argument('--audience',default='健身人群')
    args=parser.parse_args()
    article=args.article.read_text(encoding='utf-8');data=json.loads(args.evidence_result.read_text(encoding='utf-8'))
    evidence=data['evidence'];records=evidence.get('kb_cards',[])+evidence.get('web_materials',[])
    report=review_medical_interpretation(article,records,args.topic,args.audience)
    report.update(model_called=False,database_written=False,evidence_result_sha256=sha256(args.evidence_result.read_bytes()).hexdigest())
    args.output_dir.mkdir(parents=True,exist_ok=True)
    (args.output_dir/'review.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (args.output_dir/'review.html').write_text(render_report(report),encoding='utf-8')
    print(json.dumps({'configured':report['configured'],'findings':len(report['findings']),
                      'source_issues':len(report.get('source_issues',[])),'reference_issues':len(report.get('reference_issues',[])),
                      'clinical_review_complete':False,'model_called':False}))


if __name__=='__main__':main()
