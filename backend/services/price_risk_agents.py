"""Price and risk investigators: model-selected, read-only, permission-bound tools."""
from typing import Literal

from pydantic import Field

from backend.domain.procurement_rules import calculate_prices, candidate_conflict
from backend.domain.supplier_terms import record_gaps, supplier_terms
from backend.infrastructure.model_services import normalize, product_match, sourcing_match
from backend.services.background_agent import (
    Arguments, DESCRIPTIONS, Finding, Inspect, KnowledgeTools, PROMPT, Read,
    ToolRejection, run_evidence_agent,
)

PRICE_QUESTIONS=('核对报价有效期','核对数量档','核对税运费','核对汇率','补齐可比报价','确认资料外发授权')
RISK_QUESTIONS=('交付条款','来源冲突','核对预算','核对资质','复核财务资料','核对付款条款','核查司法与合规','确认资料外发授权')


class Search(Arguments):
    line_id: str=Field(min_length=1,max_length=10)
    kind: Literal['supplier','price','policy','risk']='price'
    query: str=Field(default='',max_length=180)


class Quote(Inspect):
    document_id: str=Field(min_length=1,max_length=160)


class Compare(Inspect):
    document_ids: list[str]=Field(min_length=2,max_length=4)


class Rule(Inspect):
    rule_document_id: str=Field(min_length=1,max_length=160)
    subject_document_id: str=Field(min_length=1,max_length=160)


class PriceFinding(Finding):
    topic: Literal['报价有效期','数量档','税运费','汇率','报价比较','采购制度','来源冲突']


class RiskFinding(Finding):
    topic: Literal['主体登记','资质有效期','供货交付','来源冲突','财务付款','采购制度','风险规则']


class PriceFinish(Arguments):
    outcome: Literal['complete','evidence_limited']
    findings: list[PriceFinding]=Field(default_factory=list,max_length=8)
    questions: list[Literal['核对报价有效期','核对数量档','核对税运费','核对汇率','补齐可比报价','确认资料外发授权']]=Field(default_factory=list,max_length=6)


class RiskFinish(Arguments):
    outcome: Literal['complete','evidence_limited']
    findings: list[RiskFinding]=Field(default_factory=list,max_length=8)
    questions: list[Literal['交付条款','来源冲突','核对预算','核对资质','复核财务资料','核对付款条款','核查司法与合规','确认资料外发授权']]=Field(default_factory=list,max_length=6)


class ProcurementTools(KnowledgeTools):
    def __init__(self,store,org,run,demand,queries,check_queries=None):
        super().__init__(store,org,run,queries,check_queries,allowed_kinds=('supplier','price','policy','risk'))
        self.demand=demand

    def scoped(self,line_id,kind):
        query=self.query(line_id)
        return sorted((doc for doc in self.docs.values() if doc['kind']==kind
            and self.permitted(doc['id']) and self.matches(doc,query)),key=lambda d:d['id'])

    def matches(self,doc,query):
        meta=doc['metadata'];kind=doc['kind']
        return sourcing_match(doc,query,kind) and (kind not in ('supplier','price') or
            product_match(meta['products' if kind=='supplier' else 'product'],query['name'],meta.get('capability' if kind=='supplier' else 'spec','')))

    def subject(self,line_id,identifier,kinds):
        doc=self.permitted(identifier)
        if not doc or doc['kind'] not in kinds or not self.matches(doc,self.query(line_id)):
            raise ValueError('DOCUMENT_OUT_OF_SCOPE')
        return doc

    def prices(self,line_id,docs,minimum=3):
        line=next(line for index,line in enumerate(self.demand['lines'],1) if str(index)==line_id)
        hits=[{**doc,'score':0} for doc in docs]
        return calculate_prices({'lines':[line],'budget':None},{'hits':[hits]},self.run['date'],minimum=minimum)['lines'][0]

    def record(self,doc):
        return self.present(doc,text=doc['body'][:600])


class PriceTools(ProcurementTools):
    questions=PRICE_QUESTIONS

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.questions=PRICE_QUESTIONS

    def finish(self,args,observations):
        if args.outcome=='complete' and not any(self.permitted(key) and self.docs[key]['kind']=='price' for key in self.seen):
            raise ToolRejection('PRICE_EVIDENCE_REQUIRED')
        return super().finish(args,observations)

    async def execute(self,name,args):
        if name in ('inspect_quote_gaps','compare_quotes','calculate_quote'):
            docs=([self.subject(args.line_id,args.document_id,('price',))] if name=='calculate_quote'
                  else self.scoped(args.line_id,'price'))
            result=self.prices(args.line_id,docs,minimum=1 if name=='calculate_quote' else 3)
            by_id={doc['id']:doc for doc in docs}
            # All aggregate inputs are cited locally, but only returned excerpts can be quoted.
            for doc in docs:self.used[doc['id']]={**doc,'score':0,'offset':0,'excerpt':doc['body'][:600]}
            records=[{'document':self.record(by_id[row['evidence']]),'normalized_unit_price':row['normalized'],
                      'exclusion':row['excluded'] or None} for row in result['rows'][:5]]
            summary=(f"获准报价 {len(docs)} 条，可比主体 {result['count']} 家；"
                     +(f"子集参考单价 {result['reference']:.2f} 元。" if result['reference'] is not None else '不足三个独立可比主体，参考价留空。'))
            if name=='calculate_quote':
                summary=(f"凭证归一单价 {result['reference']:.2f} 元，按需求数量计算到货金额 {result['estimate']:.2f} 元。"
                         if result['reference'] is not None else '该凭证未通过可比性检查，未计算金额。')
            return {'status':'found' if docs else 'evidence_limited','records':records,'has_more':len(docs)>5,
                    'count':result['count'],'reference':None if name=='calculate_quote' else result['reference'],'range':result['range'],
                    'quote_total':result['estimate'] if name=='calculate_quote' else None,
                    'message':('本明细没有获准提供给模型的报价；可以finish_review(evidence_limited)，findings留空，保留人工核查项。无需为了引用再搜索制度；完整本地报价由代码独立处理。'
                               if not docs else '根据已返回凭证按需继续读取、核算或比较；引文只能逐字复制，不要改写。'),
                    'summary':summary,'scope':'仅为获准外发报价子集的代码核算，不替代完整报告参考价、供应商准入或评分。',
                    'formula':'报价×(1+适用税率)×汇率÷单位系数+未含运费×汇率÷采购数量'}
        return await super().execute(name,args)


class RiskTools(ProcurementTools):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.questions=RISK_QUESTIONS

    def finish(self,args,observations):
        if args.outcome=='complete' and not any(self.permitted(key) and self.docs[key]['kind'] in ('supplier','price') for key in self.seen):
            raise ToolRejection('SUBJECT_EVIDENCE_REQUIRED')
        return super().finish(args,observations)

    async def execute(self,name,args):
        if name=='inspect_risk_gaps':
            docs=self.scoped(args.line_id,'supplier')
            records=[]
            for doc in docs[:5]:
                meta={**doc['metadata'],**supplier_terms(doc['body'],doc['metadata'])}
                gaps=record_gaps(meta,self.constraints[args.line_id])
                if meta['registry']!='verified':gaps.append('登记资料待核验')
                if not meta.get('qualification_until'):gaps.append('缺少资质有效期')
                elif meta['qualification_until']<self.run['date']:gaps.append('资料记载的资质已过期')
                if meta['qualification']=='invalid':gaps.append('资料记载的资质不符合要求')
                if meta['operation']=='inactive':gaps.append('资料记载的经营状态异常')
                if meta['delivery']!='verified':gaps.append('交付承诺待核验')
                records.append({'document':self.record(doc),'gaps':list(dict.fromkeys(gaps))})
            return {'status':'found' if docs else 'evidence_limited','records':records,'has_more':len(docs)>5,
                    'summary':f'本次检查 {min(5,len(docs))} 条获准主体凭证，缺失字段继续待核验。',
                    'scope':'仅资料核查，不是外部真实性核验，不解除或新增流程阻断。'}
        if name=='compare_evidence':
            docs=[self.subject(args.line_id,key,('supplier','price')) for key in dict.fromkeys(args.document_ids)]
            if len(docs)<2:raise ValueError('DISTINCT_DOCUMENTS_REQUIRED')
            entities={doc['metadata']['entity_id'] for doc in docs}
            kinds={doc['kind'] for doc in docs}
            if len(entities)!=1:outcome='different_entities';summary='这些凭证属于不同主体，不认定为同一主体来源冲突。'
            elif len(kinds)!=1:outcome='different_kinds';summary='主体资料与报价用途不同，不能直接认定字段冲突。'
            elif kinds=={'supplier'}:
                outcome='conflict' if candidate_conflict([doc['metadata'] for doc in docs]) else 'consistent'
                summary='同一主体的登记、经营、资质或交付字段存在差异，需人审。' if outcome=='conflict' else '所比较的主体状态字段一致；真实性仍待核验。'
            else:
                signatures={tuple(doc['metadata'].get(key) for key in ('sample_id','amount','currency','unit','quote_date','valid_until')) for doc in docs}
                outcome='quote_difference' if len(signatures)>1 else 'consistent'
                summary='报价存在样本、金额或日期差异，应核对是否版本更新；差异不自动等于造假。' if outcome=='quote_difference' else '所比较的报价字段一致。'
            return {'status':'found','outcome':outcome,'documents':[self.record(doc) for doc in docs],'summary':summary}
        if name=='check_rule':
            rule=self.permitted(args.rule_document_id)
            if not rule or rule['kind']!='risk':raise ValueError('RULE_NOT_AVAILABLE')
            subject=self.subject(args.line_id,args.subject_document_id,('supplier','price'))
            line=self.demand['lines'][int(args.line_id)-1]
            meta=rule['metadata'];facts=subject['metadata'];trigger=meta['trigger']
            match=not meta['match'] or normalize(meta['match'])==normalize(line['category'])
            outcome='unknown';reason='本项需要完整本地资料或人工核验，授权子集无法得出结论。'
            if not match:outcome='not_applicable';reason='规则品类与本条需求不匹配。'
            elif subject['kind']=='supplier':
                tests={'invalid_qualification':facts['qualification']=='invalid' or bool(facts.get('qualification_until') and facts['qualification_until']<self.run['date']),
                       'inactive_supplier':facts['operation']=='inactive','delivery_unverified':facts['delivery']!='verified'}
                if trigger in tests:
                    uncertain=trigger=='invalid_qualification' and facts['qualification']!='invalid' and (facts['qualification']=='unknown' or not facts.get('qualification_until'))
                    uncertain=uncertain or (trigger=='inactive_supplier' and facts['operation']=='unknown')
                    outcome='unknown' if uncertain else ('match' if tests[trigger] else 'no_match')
                    reason='按资料字段与固定代码规则检查；不代表真实性核验或流程解除。'
            label={'match':'资料字段命中规则','no_match':'所查字段未命中','unknown':'证据不足，结论未知','not_applicable':'规则不适用'}[outcome]
            return {'status':'found','outcome':outcome,'trigger':trigger,'configured_blocking':meta['blocking'],
                    'documents':[self.record(rule),self.record(subject)],'summary':label+'。'+reason,
                    'scope':'只读试算；报告的阻断和解除状态只由既有本地规则及人工复核流程决定。'}
        return await super().execute(name,args)


PRICE_ARGUMENTS={'search_evidence':Search,'read_evidence':Read,'inspect_quote_gaps':Inspect,
                 'calculate_quote':Quote,'compare_quotes':Inspect,'finish_review':PriceFinish}
RISK_ARGUMENTS={'search_evidence':Search,'read_evidence':Read,'inspect_risk_gaps':Inspect,
                'compare_evidence':Compare,'check_rule':Rule,'finish_review':RiskFinish}
PRICE_DESCRIPTIONS={**DESCRIPTIONS,'inspect_quote_gaps':'检查本条需求获准报价的有效期、数量档、税运费、单位和汇率缺口。',
    'calculate_quote':'以凭证编号调用代码归一报价，不接收模型给出的金额或汇率；结果仅覆盖获准资料。',
    'compare_quotes':'按固定算法比较本条需求全部获准报价，至少三个独立主体才给子集参考价；最多返回五条原文。'}
RISK_DESCRIPTIONS={**DESCRIPTIONS,'inspect_risk_gaps':'检查本条需求获准主体资料的资质、交付、经营及采购条件缺口。',
    'compare_evidence':'比较2至4份获准主体或报价凭证，区分不同主体、不同用途与同主体字段差异。',
    'check_rule':'将一份获准风险规则与一份获准主体或报价凭证作只读规则检查。未知保持未知，不解除阻断。'}


async def run_price_agent(models,store,org,run,demand,queries,*,check_queries=None,**limits):
    tools=PriceTools(store,org,run,demand,queries,check_queries)
    return await run_evidence_agent(models,run,demand,tools,version='PRICE-AGENT/1.0',
        prompt=PROMPT.replace('采购背景调查 Agent','采购价格分析 Agent').replace('供应商资料为0时，可调用缺口检查确认后直接以evidence_limited结束。','报价资料为0时，可调用报价缺口检查确认后直接以evidence_limited结束。')+'\n价格资料为0时，调用inspect_quote_gaps后以evidence_limited结束。有多家获准报价时可比较口径，有税费、币种或单位疑问时调用核算并读取凭证。金额只能来自代码返回；不得自算或改写正式价格。',
        goal='自主核查获准报价的可比性与证据缺口，需要时调用代码核算、比较和读取原文，明确授权子集范围',
        arguments=PRICE_ARGUMENTS,descriptions=PRICE_DESCRIPTIONS,**limits)


async def run_risk_agent(models,store,org,run,demand,queries,*,check_queries=None,**limits):
    tools=RiskTools(store,org,run,demand,queries,check_queries)
    return await run_evidence_agent(models,run,demand,tools,version='RISK-AGENT/1.0',
        prompt=PROMPT.replace('采购背景调查 Agent','采购风险预警 Agent')+'\n根据缺口选择比较凭证、读取风险规则或check_rule。发现异常或来源差异时，在预算内优先核对适用规则或比对来源。主体凭证为0时可以直接结束evidence_limited；不得以制度代替主体事实。核查不等于解除阻断，未知不得当作通过。',
        goal='自主识别获准证据中的风险缺口，需要时比对来源与规则，保留待核验项，禁止直接操作风险或审批状态',
        arguments=RISK_ARGUMENTS,descriptions=RISK_DESCRIPTIONS,**limits)
