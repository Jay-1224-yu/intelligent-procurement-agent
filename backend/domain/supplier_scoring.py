"""Deterministic scoring over frozen, authorized procurement evidence."""

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import re
import unicodedata

from backend.domain.supplier_risk import operating_supplier
from backend.domain.supplier_terms import record_gaps, supports_service

VERSION = 'SUPPLIER-SCORE/1.0'
WEIGHTS = {'price':30, 'delivery':20, 'quality':20, 'finance':10, 'payment':10, 'evidence':10}
LABELS = dict(zip(WEIGHTS, ('价格','交付','质量与售后','财务与信用','付款条件','资料可靠性')))
STATES = {'ready':'可排名', 'waiting':'待补充或待核验', 'excluded':'不符合条件'}


def number(value):
    return Decimal(str(value))


def rounded(value):
    return float(number(value).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def normalized(text):
    return unicodedata.normalize('NFKC', str(text or ''))


def checked(record, group, as_of):
    item = (record.get('scoring_evidence') or {}).get(group)
    return bool(item and item.get('reference') and item.get('verified_on') and item['verified_on'] <= as_of)


def supported(demand):
    return bool(demand['lines']) and all(re.search('打印机|笔记本', line['name']) for line in demand['lines'])


def warranty_points(months):
    if months is None: return 0
    return next(points for floor, points in ((36,12),(24,10),(12,8),(6,4),(0,0)) if months >= floor)


def quality_points(record, line=None):
    clauses = [clause for clause in re.split(r'[，,；;。\n]', record.get('service_terms', ''))
               if not re.search('另收费|另行收费|另计|收费另议|待确认|待核验|另议', clause)]
    service = 4 if supports_service('；'.join(clauses), '上门售后') else 0
    location = (line or {}).get('location','')
    region = record.get('region','')
    if location and not ('全国' in region or '全国' in record.get('service_terms','')
                         or region and (region in location or location in region)):
        service=0
    remote = any('远程' in clause and re.search('支持|技术|服务|维护', clause)
                 and not re.search('不提供|不支持|无法|未提供|不包含', clause) for clause in clauses)
    install = any(re.search('安装|调试|部署|驱动配置|驱动安装', clause)
                  and not re.search('不提供|不支持|无法|未提供|不包含|无需|无须', clause) for clause in clauses)
    return warranty_points(record.get('warranty_months')) + service + (2 if remote else 0) + (2 if install else 0)


def finance_points(records):
    text = ' / '.join(dict.fromkeys(normalized(r.get('financial_status')) for r in records if r.get('financial_status')))
    ratings = set(re.findall(r'信用评级\s*[为:：]?\s*(AAA|AA|A|BBB|BB|B|CCC|CC|C|D)[+-]?(?![A-Z])',text.upper()))
    debt = {number(v) for v in re.findall(r'资产负债率\s*[为:：]?\s*(-?\d+(?:\.\d+)?)\s*%', text)}
    rating = {'AAA':5,'AA':5,'A':4,'BBB':3,'BB':1,'B':1,'CCC':0,'CC':0,'C':0,'D':0}.get(next(iter(ratings)),0) if len(ratings)==1 else 0
    ratio = next(iter(debt)) if len(debt)==1 else None
    asset = (5 if ratio<=50 else 4 if ratio<65 else 2 if ratio<80 else 0) if ratio is not None and ratio>=0 else 0
    notes = [f'信用评级 {next(iter(ratings))}：{rating}/5' if len(ratings)==1 else '信用评级缺失或冲突：0/5',
             f'资产负债率 {ratio}%：{asset}/5' if ratio is not None and ratio>=0 else '资产负债率缺失、无效或冲突：0/5']
    return rating+asset, '；'.join(notes), len(ratings)>1 or len(debt)>1


def payment_points(texts):
    texts = list(dict.fromkeys(normalized(text).strip().rstrip('。') for text in texts if text))
    if len(texts)!=1:
        return 0, '付款条件未提供或有效记录不一致：0/10', bool(len(texts)>1)
    text = texts[0]
    ratios = {number(v) for v in re.findall(r'预付(?:款|比例|金)?\s*(?:为|[:：])?\s*(\d+(?:\.\d+)?)\s*%',text)}
    if re.search(r'无预付|不预付|无需预付|不收预付|验收(?:合格)?后[^，；。]*全(?:额|款)',text): ratios.add(Decimal(0))
    if len(ratios)>1: return 0, '预付款比例冲突：0/10', True
    ratio = next(iter(ratios)) if ratios else None
    prepay = (6 if ratio==0 else 5 if ratio<=20 else 4 if ratio<=30 else 2 if ratio<=50 else 0) if ratio is not None and 0<=ratio<=100 else 0
    balance = 0
    if ratio != 100:
        days = re.search(r'验收(?:合格)?后\s*(\d+)\s*(?:个)?(?:天|日)',text)
        if days: balance = 4 if int(days[1])>=30 else 3 if int(days[1])>0 else 2
        elif re.search(r'验收(?:合格)?后[^，；。]*(?:付|结清|结算)',text): balance=2
        elif re.search(r'到货后[^，；。]*(?:验收前|付款|支付|结清)',text): balance=1
    return prepay+balance, f'{text}；预付 {prepay}/6，尾款节点 {balance}/4'+('；预付比例未明确' if ratio is None else ''), False


def working_days(start, end):
    return sum((start+timedelta(days=n)).weekday()<5 for n in range(1,(end-start).days+1))


def delivery_points(line, record, query, received, as_of):
    lead = record.get('lead_time_days')
    if lead is None: return 0, '交期未提供：0/20', None
    limit = query.get('max_lead_days')
    if limit is not None:
        elapsed = working_days(received,as_of) if '工作日' in line.get('delivery','') else (as_of-received).days
        remaining = limit-elapsed
        if '工作日' not in line.get('delivery',''):
            end, pending = as_of, lead
            while pending:
                end += timedelta(days=1)
                if end.weekday()<5: pending-=1
            lead = (end-as_of).days
        if remaining<0 or lead>remaining: return 0, '按需求提交日起算，剩余交期已无法满足', 'excluded'
        ratio = number(lead)/number(remaining) if remaining else Decimal(0)
        pts = 20 if ratio<=Decimal('.5') else 17 if ratio<=Decimal('.75') else 14
        return pts, f'承诺周期 {lead}；剩余允许周期 {remaining}（同口径）：{pts}/20', None
    points = 20 if lead<=3 else 17 if lead<=7 else 14 if lead<=15 else 10 if lead<=30 else 5
    return points, f'承诺 {lead} 个工作日：{points}/20；仅评价承诺，不代表历史准时率', None


def certification_required(line):
    return [clause for clause in re.split('[，,；;。]','；'.join((line.get('quality',''),line.get('spec',''))))
            if re.search(r'认证|资质|授权|ISO\s*\d+|CCC|3C',clause,re.I)
            and not re.search('无需|不要求|不需要|不必',clause)]


def score_suppliers(demand, groups, prices, risks, queries, *, as_of, received_at):
    """Score every relevant legal entity before taking six; never query a model."""
    if not supported(demand):
        return {'version':VERSION, 'applies':False, 'reason':'第一版仅对打印机、笔记本采购启用评分，其他品类沿用原筛选规则。'}
    date_string = as_of[:10]
    today, received = date.fromisoformat(date_string), date.fromisoformat(received_at[:10])
    by_price = {item['line']:item for item in prices['lines']}
    lines = {line['id']:line for line in demand['lines']}
    by_query = {line['id']:query for line,query in zip(demand['lines'],queries)}
    by_entity = {}
    def valid_quote(quote):
        return (quote.get('normalized') is not None and quote.get('verification')=='verified'
                and quote.get('date') and quote['date']<=date_string
                and quote.get('valid_until') and quote['valid_until']>=date_string)
    for group in groups:
        for candidate in group['candidates']:
            by_entity.setdefault(candidate['id'], {'id':candidate['id'], 'name':candidate['name'], 'lines':{}})['lines'][group['line']] = candidate
    basis = '各明细有效可比报价中位数 × 采购数量，固定权重供所有供应商共用'
    if len(lines)==1:
        line_weights = {next(iter(lines)):Decimal(1)}
    else:
        amounts = {}
        for key,item in by_price.items():
            values = sorted(number(row['normalized']) for row in item['rows'] if valid_quote(row))
            if values and lines[key].get('quantity'):
                mid = len(values)//2
                median = values[mid] if len(values)%2 else (values[mid-1]+values[mid])/2
                amounts[key] = median*number(lines[key]['quantity'])
        total = sum(amounts.values())
        line_weights = {key:value/total for key,value in amounts.items()} if len(amounts)==len(lines) and total>0 else {}
    candidates = []
    blocked = {item['entity'] for item in risks['items'] if item.get('blocking') and item.get('entity')}
    global_block = any(item.get('blocking') and not item.get('entity') for item in risks['items'])
    for entity in by_entity.values():
        row = {**{key:entity[key] for key in ('id','name')}, 'state':'ready', 'reasons':[], 'warnings':[],
               'points':{}, 'breakdown':[], 'total':None, 'rank':None, 'group':None, 'line_records':{}}
        def reason(message, state='waiting'):
            row['reasons'].append(message)
            if row['state']!='excluded': row['state']=state
        if len(entity['lines'])!=len(lines): reason('无法覆盖整单全部明细','excluded')
        if entity['id'] in blocked: reason('存在未解除的供应商阻断事项','excluded')
        if global_block: reason('整单存在未解除的阻断事项','excluded')
        records, quotes, bid_total, leads = [], [], Decimal(0), []
        delivery, quality = Decimal(0), Decimal(0)
        for line_id,line in lines.items():
            candidate = entity['lines'].get(line_id)
            if not candidate: continue
            complete_demand = bool(line.get('quantity') and line.get('unit') and line.get('spec'))
            if not complete_demand: reason(f'明细 {line_id}：需求数量、单位或关键规格尚未确认')
            latest = max(r['date'] for r in candidate['records'])
            current = [r for r in candidate['records'] if r['date']==latest]
            critical = ('model_name','operation','registry','qualification','qualification_until','available_qty','availability_unit','lead_time_days','warranty_months','service_terms')
            conflicted = len({tuple(str(r.get(key)) for key in critical) for r in current})>1
            if conflicted:
                reason(f'明细 {line_id}：同日有效记录的关键供货条件冲突')
            elif not operating_supplier({**candidate,'records':current}):
                status = (candidate.get('registration') or {}).get('status')
                inactive = status in ('注销','吊销','不存续') or any(r['operation']=='inactive' for r in current)
                reason(f'明细 {line_id}：经营状态不符合要求' if inactive else f'明细 {line_id}：正常经营依据待核验', 'excluded' if inactive else 'waiting')
            record = sorted(current,key=lambda r:(r.get('rev',1),r['evidence']))[-1]
            row['line_records'][line_id] = record
            records.extend(current)
            gaps = record_gaps(record,by_query[line_id])
            if gaps:
                missing = record.get('available_qty') is None or record.get('lead_time_days') is None and by_query[line_id].get('max_lead_days') is not None
                pending = missing or any('未确认' in gap for gap in gaps) or ('质保期限未满足' in gaps and record.get('warranty_months') is None)
                reason(f'明细 {line_id}：'+ '、'.join(gaps), 'waiting' if pending or conflicted else 'excluded')
            required = certification_required(line)
            if required:
                required_names = re.findall(r'ISO\s*\d+|CCC|3C|经销授权', '；'.join(required), re.I)
                supplied = normalized(record.get('qualification_terms','') + record.get('capability',''))
                if record.get('qualification')=='invalid' or record.get('qualification_until') and record['qualification_until']<date_string:
                    reason(f'明细 {line_id}：必需资质无效或已过期','excluded')
                elif not required_names or record.get('qualification')!='valid' or not record.get('qualification_until') or any(normalized(name).lower().replace(' ','') not in supplied.lower().replace(' ','') for name in required_names):
                    reason(f'明细 {line_id}：必需资质及有效期证明待核验')
            valid = [q for q in by_price[line_id]['rows'] if q['entity_id']==entity['id'] and valid_quote(q) and complete_demand
                     and (not q.get('model_name') or not record.get('model_name')
                          or normalized(q['model_name']).lower()==normalized(record['model_name']).lower())]
            if valid:
                quote = valid[0]; quotes.append(quote)
                bid_total += (number(quote['normalized'])*number(line['quantity'])).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
            else: reason(f'明细 {line_id}：缺少有效的已核验同口径报价')
            dp,desc,failure = delivery_points(line,record,by_query[line_id],received,today)
            if failure: reason(f'明细 {line_id}：'+desc, failure)
            weight = line_weights.get(line_id,Decimal(0))
            quality += weight*quality_points(record,line)
            if record.get('lead_time_days') is not None: leads.append(record['lead_time_days'])
            for key,pts,description in (('quality',quality_points(record,line),
                f"质保 {record.get('warranty_months') if record.get('warranty_months') is not None else '未提供'} 个月；售后：{record.get('service_terms') or '未提供'}；上门维修须覆盖交付地点"),):
                row['breakdown'].append({'item':LABELS[key], 'line':line_id, 'points':pts, 'maximum':20,
                                         'basis':description, 'evidence':[record['evidence']], 'state':'recorded'})
        def deadline(key):
            limit=by_query[key].get('max_lead_days')
            end=received
            if '工作日' in lines[key].get('delivery',''):
                remaining=limit
                while remaining:
                    end+=timedelta(days=1)
                    if end.weekday()<5: remaining-=1
                return end
            return end+timedelta(days=limit)
        constrained=[key for key in lines if by_query[key].get('max_lead_days') is not None]
        strictest=min(constrained,key=deadline) if constrained else next(iter(lines))
        overall_lead=max(leads) if len(leads)==len(lines) else None
        if overall_lead is None and constrained: reason('整单供货周期未齐全，无法确认整单按期完成')
        delivery,delivery_desc,delivery_failure=delivery_points(lines[strictest],{'lead_time_days':overall_lead},by_query[strictest],received,today)
        if delivery_failure: reason('整单：'+delivery_desc,delivery_failure)
        row['breakdown'].append({'item':'交付','line':'整单','points':delivery,'maximum':20,
            'basis':'按整单最晚完成时间及最早需求期限比较；'+delivery_desc,'evidence':list(dict.fromkeys(r['evidence'] for r in records)),'state':'recorded'})
        if not line_weights: reason('明细基准金额不足，无法确定所有供应商共同使用的固定权重')
        budget = demand.get('budget')
        if budget and budget['comparable'] and len(quotes)==len(lines) and bid_total>number(budget['amount']):
            reason('整单含税到货金额超过审批预算','excluded')
        finance,finance_desc,finance_conflict = finance_points(records)
        payment_texts = []
        for line_id,record in row['line_records'].items():
            quote = next((q for q in quotes if q in by_price[line_id]['rows']),None)
            terms = (quote or {}).get('payment_terms') or record.get('payment_terms')
            if terms: payment_texts.append(terms)
        payment,payment_desc,payment_conflict = payment_points(payment_texts)
        if len(lines)>1 and (payment_conflict or len(payment_texts)!=len(lines)):
            reason('各明细尚未确认统一有效的整单付款条件')
        refs = list(dict.fromkeys(r['evidence'] for r in records))
        used_sources = [*records,*quotes]
        traced = sum(bool(item.get('evidence') and (item.get('source') or item in quotes)) for item in used_sources)
        trace_score = 2 if used_sources and traced==len(used_sources) else 1 if traced else 0
        dates = [bool((r.get('scoring_evidence') or {}).get('issued_on') and (r.get('scoring_evidence') or {})['issued_on']<=date_string) for r in records]
        dates.extend(bool(q.get('date') and q.get('valid_until') and q['date']<=date_string<=q['valid_until']) for q in quotes)
        time_score = 2 if dates and all(dates) else 1 if any(dates) else 0
        identity = bool(records) and all(checked(r,'identity',date_string) for r in records)
        supply = bool(records) and all(checked(r,'supply_service',date_string) for r in records)
        financial = bool(records) and all(checked(r,'finance_payment',date_string) and (r.get('scoring_evidence') or {}).get('finance_period') for r in records)
        verified_price = len(quotes)==len(lines) and all(q.get('verification')=='verified' for q in quotes)
        verification = int(identity)+int(supply)+int(financial)+int(verified_price)
        consistency = 0 if finance_conflict or payment_conflict or any('冲突' in message for message in row['reasons']) else 2
        evidence = trace_score+time_score+verification+consistency
        row['points'] = {'delivery':rounded(delivery), 'quality':rounded(quality), 'finance':finance, 'payment':payment, 'evidence':evidence}
        for key,pts,desc in (('finance',finance,finance_desc),('payment',payment,payment_desc),('evidence',evidence,
                            f'来源 {trace_score}/2；时效 {time_score}/2；核验 {verification}/4；一致性 {consistency}/2')):
            row['breakdown'].append({'item':LABELS[key], 'line':'整单', 'points':pts, 'maximum':WEIGHTS[key],
                                     'basis':desc,'evidence':refs,'state':'verified' if key!='evidence' and financial else 'pending'})
        if not identity: row['warnings'].append('主体核验凭证待补充；演练快照不视为真实外部核验')
        if not supply: row['warnings'].append('交付与售后承诺待核验')
        if not financial: row['warnings'].append('财务期间、财务与付款凭证待核验')
        if any(not r.get('qualification_until') for r in records): row['warnings'].append('资质有效期未提供；必需资质须补证')
        row['bid_total'] = rounded(bid_total) if len(quotes)==len(lines) else None
        row['lead_days'] = max(leads) if len(leads)==len(lines) else None
        row['_base'] = delivery+quality+finance+payment+evidence
        candidates.append(row)
    ready = [row for row in candidates if row['state']=='ready']
    minimum = min((number(row['bid_total']) for row in ready),default=None)
    for row in candidates:
        if row['state']=='ready':
            price = 30*minimum/number(row['bid_total'])
            row['points']['price'] = rounded(price)
            row['total_exact'] = str(row['_base']+price)
            row['total'] = rounded(row['_base']+price)
            row['breakdown'].insert(0,{'item':'价格','line':'整单','points':rounded(price),'maximum':30,
                'basis':f"30 × 最低有效整单金额 {minimum} ÷ 本供应商金额 {row['bid_total']}", 'evidence':[], 'state':'verified'})
        row.pop('_base')
        row['reasons'] = list(dict.fromkeys(row['reasons']))
    ready.sort(key=lambda row:(-number(row['total_exact']),number(row['bid_total']),row['lead_days'] if row['lead_days'] is not None else float('inf'),row['id']))
    for index,row in enumerate(ready,1):
        row['rank']=index
        row['group']='推荐' if index<=3 else '备选' if index<=6 else '未入围'
    order = [row['id'] for row in ready[:6]]
    filtered = [{**group,'candidates':[{**candidate,'records':[next(row for row in ready if row['id']==candidate['id'])['line_records'][group['line']]]}
                 for candidate in group['candidates'] if candidate['id'] in order]} for group in groups]
    for row in candidates: row.pop('line_records')
    return {'version':VERSION,'applies':True,'as_of':as_of,'weights':WEIGHTS,'line_weights':{key:str(value) for key,value in line_weights.items()},
            'weight_basis':basis,'minimum_bid':rounded(minimum) if minimum is not None else None,
            'candidates':ready+[row for row in candidates if row['state']!='ready'], 'supplier_order':order, 'groups':filtered,
            'ready_count':len(ready), 'waiting_count':sum(row['state']=='waiting' for row in candidates),
            'excluded_count':sum(row['state']=='excluded' for row in candidates)}
