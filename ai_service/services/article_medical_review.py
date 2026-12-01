"""Source-conditioned interpretation warnings, not clinician approval or general entailment."""
from hashlib import sha256
import re
from services.article_materials import plain_abstract,topic_profile
from services.article_paragraphs import paragraphs


def equal_split_check(weight,rate_bounds,meal_counts,stated_bounds):
    if weight<=0 or len(rate_bounds)!=2 or len(stated_bounds)!=2 or not meal_counts or any(type(n) is not int or n<=0 for n in meal_counts):raise ValueError('invalid_meal_arithmetic')
    daily=[weight*rate_bounds[0],weight*rate_bounds[1]]
    per_count={str(n):[daily[0]/n,daily[1]/n] for n in meal_counts}
    covers=all(stated_bounds[0]-1<=bounds[0] and stated_bounds[1]+1>=bounds[1] for bounds in per_count.values())
    return {'daily_grams':daily,'equal_split_grams':per_count,'stated_bounds_cover_all_splits':covers,
            'assumption':'equal split, not an optimal-meal-dose recommendation','clinical_review_complete':False}


def interpretation_guardrails(topic=None):
    from services.article_vitamin_review import is_vitamin_d_topic
    if is_vitamin_d_topic(topic):
        return ('摘要节选不是全文；每项建议须保留人群、用途和例外，不编造参考来源。'
            '维生素D的生理需要、一般筛查、预防性补充和确诊缺乏治疗必须区分。'
            '证据不足不是已证实无效；一般健康人群结论不能否定患者治疗。'
            '微克、IU与血液浓度不可混同；1微克维生素D对应40IU，算术示例不是个人剂量。'
            '可耐受最高摄入量不是推荐目标；不得以疲劳诊断缺乏或给所有人固定日晒分钟。'
            '注明国外指南背景与年龄/孕哺边界；不把参考摄入量直接写成中国个人补充处方。')
    return ('摘要节选不是全文，未见某建议不等于原文没有；不得依据节选写“文献未给数值”。'
        '不由去脂体重统计折点推断多余蛋白的代谢去向；效应修饰分析不是特定人群必须增量的处方。'
        '食物掌心/杯/块/个数不等于相同蛋白质克数，未核算不得保证份数自然达标。'
        '餐次与算术分摊不是生理最佳剂量；特定能量缺口下的建议必须保留人群和条件。'
        '急性肌肉蛋白合成不等于长期增肌，单个研究的生化指标不等于恢复或表现获益。'
        '文献给出分人群区间时，不得把它改写成无数值或普适剂量；不编造“双方学者”争论。')


def review_medical_interpretation(article,records,topic,audience):
    from services.article_vitamin_review import is_vitamin_d_topic, review_vitamin_d
    if is_vitamin_d_topic(topic):
        return review_vitamin_d(article, records)
    configured=topic_profile(topic,audience)=='adult_resistance_protein'
    if not configured:return {'configured':False,'findings':[],'clinical_review_complete':False,'coverage_complete':False}
    by_pmid={}
    for row in records:
        pmid=str(row.get('pmid') or '')
        if pmid:by_pmid.setdefault(pmid,[]).append(row)
    source_issues=[]
    def content(pmid):
        variants={plain_abstract(row.get('content')) for row in by_pmid.get(pmid,[]) if plain_abstract(row.get('content'))}
        if len(variants)>1:
            source_issues.append({'code':'conflicting_source_contents','pmid':pmid,'severity':'manual_review'})
            return ''
        return next(iter(variants),'')
    diet=content('42867412');biomarker=content('42828502')
    diet_has_ranges=bool(re.search(r'1[.]6\s*[-–‒—]\s*2[.]2',diet) and re.search(r'1[.]9\s*[-–‒—]\s*3[.]2',diet))
    deficit_context='sustained energy deficits' in diet.lower()
    biomarker_limited='absence of direct assessments of recovery or performance' in biomarker.lower()
    ref_body=article.split('【#REF_LIST#】',1)[1] if '【#REF_LIST#】' in article else ''
    ref_candidates={};reference_issues=[]
    for number,text in re.findall(r'^\[(\d+)\]([^\n]*)',ref_body,re.M):
        pmids=re.findall(r'PMID\s*[:：]\s*(\d+)',text,re.I)
        ref_candidates.setdefault(number,[]).append(set(pmids))
    refs={}
    for number,entries in ref_candidates.items():
        values=set().union(*entries)
        if len(entries)!=1 or len(values)!=1:
            reference_issues.append({'code':'ambiguous_reference_identity','reference':number,'severity':'manual_review'})
        else:refs[number]=next(iter(values))
    nodes,_=paragraphs(article);findings=[]
    def emit(node,code,why,pmid=None,extra=None):
        finding={'paragraph_id':node['paragraph_id'],'article_start':node['start'],'article_end':node['end'],
            'utf16_start':len(article[:node['start']].encode('utf-16-le'))//2,
            'utf16_end':len(article[:node['end']].encode('utf-16-le'))//2,
            'text':node['text'],'parent_paragraph_start':node.get('parent_start',node['start']),'code':code,'reason':why,'severity':'manual_review','clinical_review_complete':False}
        if pmid:finding['source_pmid']=pmid
        if extra:finding['details']=extra
        findings.append(finding)
    for paragraph in nodes:
        if paragraph['kind']!='prose':continue
        # Chinese sentence boundaries preserve decimal points and numbered references.
        # Contrast clauses must not inherit a preceding negation or condition.
        for match in re.finditer(r'[^。！？；;\n]+(?:[。！？；;]|$)',paragraph['text']):
            sentence=match.group(0)
            cuts=[0]+[m.start() for m in re.finditer(r'但是|然而|不过|但(?!是)',sentence)]+[len(sentence)]
            for left,right in zip(sorted(set(cuts)),sorted(set(cuts))[1:]):
                raw=sentence[left:right];trim=len(raw)-len(raw.lstrip());value=raw.strip()
                if not value:continue
                start=paragraph['start']+match.start()+left+trim
                node=dict(paragraph,text=value,start=start,end=start+len(value),parent_start=paragraph['start'])
                text=node['text'];cited={refs[n] for n in re.findall(r'\[(\d+)\]',text) if n in refs}
                negative=bool(re.search(r'不能(?:据此|从|把)|不应(?:据此|把)|无法(?:据此|由)|不代表|并不意味着',text))
                if not negative and re.search(r'(?:超出|多余).{0,35}(?:能量|消耗).{0,20}(?:不是|而非|而不是).{0,12}肌肉',text):
                    emit(node,'metabolic_fate_not_established_by_ffm_plateau','去脂体重统计关系不能直接证明多余蛋白的代谢去向。','28698222')
                portion_refuted=bool(re.search(r'(?:不把|不能把|不应把).{0,70}(?:视为|当作).{0,12}(?:等量|等蛋白)',text))
                if not negative and not portion_refuted and re.search(r'一份.{0,100}(?:掌心|鸡蛋|一杯|一块)',text):
                    emit(node,'unmeasured_food_portion_equivalence','份量、食物种类和生熟未核算，不能视作等蛋白交换。')
                if not negative and re.search(r'(?:每餐|一天).{0,60}(?:一到两份|一两份|1[~—-]2份).{0,60}(?:自然|自动|一定).{0,18}(?:参考|达标|足够)',text):
                    emit(node,'portion_count_does_not_guarantee_daily_target','份数不能替代实际克数与标签/成分数据。')
                if not negative and re.search(r'体重基数大|训练量大',text) and re.search(r'区间上端.{0,12}更稳妥',text):
                    emit(node,'unsupported_automatic_upper_range_choice','人群特征需要个体评估，现有材料不足以自动指定区间上端。','28642676')
                if re.search(r'性价比最高|唯一最佳方案|保证增肌',text) and not re.search(r'(?:不能|不应|无法|不得)(?:宣称|承诺|声称)?[“\"]?(?:性价比最高|唯一最佳方案|保证增肌)',text):
                    emit(node,'unsupported_practice_superlative','本次证据没有比较经济性或保证个人效果。')
                if not negative and re.search(r'训练多年|训练年限较长|经验丰富',text) and re.search(r'区间上端|必须.*上限',text):
                    emit(node,'moderator_association_not_a_dose_prescription','研究效应修饰关系不等于训练经验决定摄入区间上端。','28698222')
                if diet_has_ranges and '42867412' in cited and not re.search(r'并非.{0,12}(?:没有|未)(?:给出|提供|列出)|不能.{0,12}(?:说|认为).{0,8}(?:没有|未)',text) and re.search(r'(?:未|没有).{0,6}(?:给出|提供|列出).{0,16}(?:数值|剂量|区间)',text):
                    emit(node,'source_dose_ranges_omitted_from_interpretation','实际摘要第6/7点给出分人群剂量，需要核对否定性概括。','42867412')
                if deficit_context and re.search(r'至少三(?:餐|次)',text) and not re.search(r'能量缺口|热量缺口|减脂|减重|能量限制',text):
                    emit(node,'meal_frequency_condition_needs_review','该来源的至少三次建议具有活动/运动人群及持续能量缺口条件，不是所有人统一餐次。','42867412')
                if biomarker_limited and not negative and re.search(r'(?:鹰嘴豆|水解物|CPH).{0,60}(?:证实|证明|显著改善|可以).{0,25}(?:恢复|运动表现)',text,re.I):
                    emit(node,'biomarkers_do_not_establish_recovery_benefit','该试验没有直接测量恢复或运动表现，不能由生化指标推出实际获益。','42828502')
                # Narrow reproducible arithmetic case seen in the real draft; no clinical dose inference.
                if all(value in text for value in ('70公斤','1.4','2.0','三到四餐')) and re.search(r'25[~—–～-]40',text):
                    arithmetic=equal_split_check(70,[1.4,2.0],[3,4],[25,40])
                    if not arithmetic['stated_bounds_cover_all_splits']:emit(node,'meal_split_arithmetic_mismatch','等分三餐与四餐不能都概括为25—40克。',extra=arithmetic)
    return {'configured':True,'profile':'adult_resistance_protein','findings':findings,
        'requires_review':True,'clinical_review_complete':False,'coverage_complete':False,
        'source_issues':source_issues,'reference_issues':reference_issues,
        'review_granularity':'sentence_and_contrast_clause','article_sha256':sha256(article.encode()).hexdigest(),
        'source_conditions':{'diet_has_dose_ranges':diet_has_ranges,'diet_meal_advice_is_deficit_conditioned':deficit_context,
                             'hydrolysate_trial_lacks_direct_recovery_outcome':biomarker_limited},
        'sources':[{'pmid':pmid,'content_sha256':sha256(str(row.get('content') or '').encode()).hexdigest(),
                    'access_level':'supplied_abstract_not_full_text'} for pmid,rows in by_pmid.items() for row in rows],
        'automatic_publication_allowed':False}
