import copy
from datetime import date
import json
import unittest
from io import BytesIO
from zipfile import ZipFile

from backend.domain.supplier_scoring import (score_suppliers, warranty_points, quality_points,
    finance_points, payment_points, delivery_points, VERSION)
from backend.services.workflow import query_list
from backend.services.report_output import block, report_view, word_report
from tests import test_workbench as fixtures


class ReportProcessRecordTests(unittest.TestCase):
    def test_legacy_snapshots_hide_all_agent_records_without_changing_storage(self):
        sections=[]
        for role in ('需求概况','背景','价格','风险','采购建议'):
            section=block(role,text=[role+'分析结论',
                role+' Agent VERSION/1 · 本轮核查已结束 · 模型调用 2 次，工具调用 2 次。'])
            if role=='背景':
                section['text'].append('Agent 自主选择只读工具并根据反馈继续核查。其摘录及建议不代表工商、财务或资质真实性核验；评分和准入仍由代码执行。')
                section['details']=block('Agent 工具调查记录',columns=['操作'],rows=[['读取凭证']])
            else:
                section['text'].append('Agent 根据工具反馈选择后续核查；仅处理获准提供给模型的资料。金额、评分、准入与审批状态由本地代码及人工复核流程决定。')
                section['agent_activity']=block(role+' Agent 工具核查记录',columns=['操作'],rows=[['结束本轮核查']])
            sections.append(section)
        sections[3]['details']=block('流程风险与处置',columns=['风险'],rows=[['核对资质']])
        sections[4]['scoring']=block('供应商评分与入围结果',columns=['候选'],rows=[['供应商A']])
        sections[0]['text'].append('需求概况 Agent 是申请人原文的一部分。')
        legacy={'task':'T-OLD','n':1,'state':'approved','sections':sections}
        content={'locked_views':{'manager':copy.deepcopy(legacy),'shared':copy.deepcopy(legacy)}}
        stored=copy.deepcopy(content)
        for role in ('manager','requester','reviewer','procurement'):
            with self.subTest(role=role):
                visible=report_view({'state':'approved'},content,{}, {'role':role})
                for index,section in enumerate(visible['sections']):
                    self.assertNotIn('agent_activity',section)
                    self.assertEqual(section['text'][0],sections[index]['heading']+'分析结论')
                text=json.dumps(visible,ensure_ascii=False)
                self.assertNotIn('Agent 工具',text)
                self.assertNotIn('模型调用',text)
                self.assertIn('流程风险与处置',text)
                self.assertIn('供应商评分与入围结果',text)
                self.assertIn('需求概况 Agent 是申请人原文的一部分。',text)
        with ZipFile(BytesIO(word_report(legacy))) as word:
            xml=word.read('word/document.xml').decode()
            self.assertNotIn('Agent 工具',xml)
            self.assertNotIn('模型调用',xml)
            self.assertIn('流程风险与处置',xml)
            self.assertIn('供应商评分与入围结果',xml)
        self.assertEqual(content,stored)
        self.assertEqual(legacy,stored['locked_views']['shared'])


class ScoringRulesTests(unittest.TestCase):
    def scenario(self, count=8, multiple=False):
        lines = [{'id':'1','name':'笔记本电脑','spec':'16GB内存','quantity':10,'unit':'台','category':'办公用品',
                  'quality':'','location':'上海','delivery':'','model_name':'','suppliers':[]}]
        if multiple: lines.append({**lines[0],'id':'2','name':'打印机','quantity':2})
        demand = {'lines':lines,'budget':None}
        groups, prices = [], []
        for line in lines:
            candidates, quotes = [], []
            for n in range(count):
                entity = f'S{n}'
                record = {**fixtures.supplier_meta(entity,entity),'products':line['name'],'availability_unit':'台',
                    'model_name':'M','warranty_months':36,'service_terms':'包含上门维修、远程技术支持、安装调试',
                    'financial_status':'信用评级AA；资产负债率50%','payment_terms':'无预付；验收合格后30天支付全款',
                    'evidence':f'D-{line["id"]}-{n}','source':'固定凭证','date':fixtures.TODAY,'rev':1}
                candidates.append({'id':entity,'name':entity,'records':[record],'conflict':False})
                quotes.append({'entity_id':entity,'normalized':100+n*10,'verification':'verified',
                    'model_name':'M','date':fixtures.TODAY,'valid_until':fixtures.FUTURE,'evidence':f'Q-{line["id"]}-{n}',
                    'payment_terms':record['payment_terms']})
            groups.append({'line':line['id'],'candidates':candidates,'unconfirmed':[]})
            prices.append({'line':line['id'],'rows':quotes,'reference':None})
        return demand, groups, {'lines':prices}, {'items':[]}

    def score(self, scenario):
        demand,groups,prices,risks=scenario
        return score_suppliers(demand,groups,prices,risks,query_list(demand,'评分'),
                              as_of=fixtures.TODAY+'T12:00:00+08:00',received_at=fixtures.TODAY+'T10:00:00+08:00')

    def test_price_formula_all_candidates_then_six_and_stable_ties(self):
        scenario=self.scenario()
        result=self.score(scenario)
        self.assertEqual(result['supplier_order'],['S0','S1','S2','S3','S4','S5'])
        self.assertEqual(result['ready_count'],8)
        self.assertEqual([r['group'] for r in result['candidates'][:6]],['推荐']*3+['备选']*3)
        self.assertEqual(result['candidates'][1]['points']['price'],27.27)
        self.assertTrue(all(0<=r['total']<=100 for r in result['candidates']))
        scenario[2]['lines'][0]['rows'][-1]['normalized']=50
        self.assertEqual(self.score(scenario)['supplier_order'][0],'S7')

    def test_missing_pending_and_rejected_do_not_fill_six_slots(self):
        scenario=self.scenario(4)
        scenario[2]['lines'][0]['rows'][0]['normalized']=None
        scenario[1][0]['candidates'][1]['records'][0]['available_qty']=None
        scenario[1][0]['candidates'][2]['records'][0]['available_qty']=1
        result=self.score(scenario)
        self.assertEqual(result['supplier_order'],['S3'])
        self.assertEqual((result['waiting_count'],result['excluded_count']),(2,1))
        self.assertTrue(all(r['total'] is None for r in result['candidates'][1:]))

    def test_missing_noncritical_values_stay_zero_without_renormalizing(self):
        scenario=self.scenario(1)
        record=scenario[1][0]['candidates'][0]['records'][0]
        record.update(warranty_months=None,service_terms='',financial_status='',payment_terms='')
        scenario[2]['lines'][0]['rows'][0]['payment_terms']=''
        result=self.score(scenario)['candidates'][0]
        self.assertEqual(result['state'],'ready')
        self.assertEqual([result['points'][key] for key in ('quality','finance','payment')],[0,0,0])
        self.assertLess(result['total'],60)
        self.assertTrue(result['warnings'])

    def test_warranty_and_service_thresholds_denials_and_fees(self):
        for months,expected in ((None,0),(0,0),(5,0),(6,4),(11,4),(12,8),(23,8),(24,10),(35,10),(36,12)):
            self.assertEqual(warranty_points(months),expected)
        self.assertEqual(quality_points({'service_terms':'原厂维修；标准交付指导；远程支持'}),2)
        self.assertEqual(quality_points({'service_terms':'不提供上门安装；上门维修另收费；远程支持待确认'}),0)
        self.assertEqual(quality_points({'warranty_months':36,'service_terms':'上门维修；安装部署；远程支持'}),20)

    def test_finance_thresholds_and_conflicts(self):
        for ratio,expected in ((50,10),(50.01,9),(64.99,9),(65,7),(79.99,7),(80,5)):
            points,_,_=finance_points([{'financial_status':f'信用评级AA；资产负债率{ratio}%'}])
            self.assertEqual(points,expected)
        points,_,conflict=finance_points([{'financial_status':'信用评级AA；资产负债率30%'},{'financial_status':'信用评级B；资产负债率80%'}])
        self.assertEqual(points,0);self.assertTrue(conflict)

    def test_payment_thresholds_unknown_and_full_prepayment(self):
        for ratio,expected in ((0,10),(20,9),(20.01,8),(30,8),(30.01,6),(50,6),(50.01,4),(100,0)):
            self.assertEqual(payment_points([f'预付{ratio}%；验收合格后30天支付余款'])[0],expected)
        self.assertEqual(payment_points(['月结45天'])[0],0)
        self.assertEqual(payment_points(['验收后结清余款'])[0],2)
        self.assertEqual(payment_points(['无预付；验收后付款'])[0],8)

    def test_delivery_remaining_deadline_and_calendar_days(self):
        line={'delivery':'10个工作日内交付'}
        for lead,expected in ((5,20),(7,17),(10,14)):
            self.assertEqual(delivery_points(line,{'lead_time_days':lead},{'max_lead_days':10},date(2026,12,10),date(2026,12,10))[0],expected)
        self.assertEqual(delivery_points(line,{'lead_time_days':10},{'max_lead_days':10},date(2026,12,10),date(2026,12,11))[2],'excluded')
        # A Friday's five-working-day promise takes seven calendar days.
        self.assertEqual(delivery_points({'delivery':'5天内交付'},{'lead_time_days':5},{'max_lead_days':5},date(2026,12,11),date(2026,12,11))[2],'excluded')

    def test_required_qualification_and_conflicting_records_cannot_be_scored(self):
        scenario=self.scenario(2)
        scenario[0]['lines'][0]['quality']='要求3C认证'
        scenario[1][0]['candidates'][0]['records'][0]['qualification_until']=None
        scenario[1][0]['candidates'][1]['records'][0]['qualification_terms']='3C认证已核验'
        result=self.score(scenario)
        self.assertEqual(result['supplier_order'],['S1'])
        self.assertEqual(result['candidates'][1]['state'],'waiting')
        scenario=self.scenario(1)
        candidate=scenario[1][0]['candidates'][0]
        candidate['records'].append({**candidate['records'][0],'evidence':'conflict','available_qty':1})
        self.assertEqual(self.score(scenario)['waiting_count'],1)

    def test_multiline_common_suppliers_fixed_weights_and_unified_payment(self):
        scenario=self.scenario(2,True)
        scenario[1][1]['candidates'].pop()
        result=self.score(scenario)
        self.assertEqual(result['supplier_order'],['S0'])
        self.assertEqual(len(result['line_weights']),2)
        scenario=self.scenario(1,True)
        scenario[2]['lines'][1]['rows'][0]['payment_terms']='预付50%；验收后付尾款'
        self.assertEqual(self.score(scenario)['waiting_count'],1)

    def test_budget_global_blocks_scope_and_input_immutability(self):
        scenario=self.scenario(1)
        frozen=copy.deepcopy(scenario)
        result=self.score(scenario)
        self.assertEqual(scenario,frozen)
        scenario[0]['budget']={'amount':1,'comparable':True}
        self.assertEqual(self.score(scenario)['excluded_count'],1)
        scenario=self.scenario(1);scenario[3]['items']=[{'blocking':True,'entity':None}]
        self.assertEqual(self.score(scenario)['excluded_count'],1)
        scenario[0]['lines'][0]['name']='办公椅'
        self.assertFalse(self.score(scenario)['applies'])


class ScoringWorkflowTests(unittest.TestCase):
    setUp=fixtures.WorkbenchTests.setUp
    call=fixtures.WorkbenchTests.call
    good=fixtures.WorkbenchTests.good
    parsed=fixtures.WorkbenchTests.parsed
    dash=fixtures.WorkbenchTests.dash
    route=fixtures.WorkbenchTests.route
    submit=fixtures.WorkbenchTests.submit
    node=fixtures.WorkbenchTests.node
    review=fixtures.WorkbenchTests.review
    approve=fixtures.WorkbenchTests.approve
    doc=fixtures.WorkbenchTests.doc

    def seed_equipment(self,count=8,pending=False):
        ids=[]
        for n in range(count):
            entity=f'L{n}'
            ids.append(self.doc('supplier',{**fixtures.supplier_meta(entity,entity),'products':'笔记本电脑',
                'capability':'14英寸,16GB内存,512GB固态硬盘,支持无线网络','availability_unit':'台',
                'warranty_months':36,'service_terms':'上门维修、远程技术支持、安装部署',
                'financial_status':'信用评级AA；资产负债率50%','payment_terms':'无预付；验收后30天付款'},entity))
            quote=fixtures.price_meta(entity,4000+n*100,product='笔记本电脑',spec='14英寸,16GB内存,512GB固态硬盘,支持无线网络',
                unit='台',target_unit='台',min_qty=1,max_qty=100,payment_terms='无预付；验收后30天付款')
            if pending:quote['verification']='pending'
            self.doc('price',quote,'报价'+entity)
        return ids

    def test_scoring_two_complete_purchases_and_report_freeze(self):
        self.route();ids=self.seed_equipment()
        for n in range(2):
            task=self.submit(fixtures.LAPTOP_REQUEST,key=f'score-{n}');self.node()
            path=f'/api/tasks/{task}/reports/1'
            before=self.parsed('buyer','GET',path)
            for section in before['sections']:
                self.assertNotIn('agent_activity',section)
            self.assertNotIn('Agent 工具调查记录',json.dumps(before,ensure_ascii=False))
            self.assertNotIn('模型调用',json.dumps(before,ensure_ascii=False))
            draft=self.good('buyer','GET',path+'/word')
            with ZipFile(BytesIO(draft.content)) as word:
                self.assertNotIn('Agent 工具',word.read('word/document.xml').decode())
            self.assertIn('流程风险与处置',before['sections'][3]['details']['heading'])
            score=before['sections'][4]['scoring']
            self.assertEqual(len(score['rows']),6)
            self.assertEqual([r[2] for r in score['rows']],['推荐']*3+['备选']*3)
            self.assertIn(VERSION,json.dumps(score))
            self.approve(task)
            frozen=self.parsed('buyer','GET',path)
            purchase=f'/api/tasks/{task}/purchase/progress'
            self.good('proc','POST',purchase,{'revision':0,'status':'processing','note':'开始采购'})
            options=next(t for t in self.dash('proc')['tasks'] if t['id']==task)['purchase']['supplier_options']
            self.assertEqual(len(options),6)
            self.good('proc','POST',purchase,{'revision':1,'status':'ordered','note':'确认订单','order':{
                'supplier_id':options[0]['id'],'number':f'PO-SCORE-{n}','contract_reference':'QUOTE-SCORE',
                'selection_reason':'评分最高且条件符合','expected_on':fixtures.TODAY,
                'items':[{'line':'1','quantity':10,'unit_price':4000}]}})
            self.good('proc','POST',purchase,{'revision':2,'status':'received','note':'已到货','received_on':fixtures.TODAY,'receipt_note':'数量完整'})
            self.good('proc','POST',purchase,{'revision':3,'status':'completed','note':'验收完成','accepted_on':fixtures.TODAY,'acceptance':'功能服务符合要求'})
            self.assertEqual(next(t for t in self.dash('proc')['tasks'] if t['id']==task)['purchase']['status'],'completed')
            formal=self.good('buyer','GET',path+'/word?formal=true')
            with ZipFile(BytesIO(formal.content)) as word:
                self.assertIsNone(word.testzip())
                self.assertIn('供应商评分与入围结果',word.read('word/document.xml').decode())
                self.assertNotIn('Agent 工具',word.read('word/document.xml').decode())
                self.assertNotIn('模型调用',word.read('word/document.xml').decode())
            async def alter():
                store=self.client.app.state.store
                store.execute('UPDATE knowledge SET active=0 WHERE id=?',ids[0])
            self.client.portal.call(alter)
            self.assertEqual(self.parsed('buyer','GET',path),frozen)

    def test_pending_quote_blocks_approval_and_is_explained(self):
        self.route();self.seed_equipment(count=1,pending=True)
        task=self.submit(fixtures.LAPTOP_REQUEST);self.node()
        report=self.parsed('buyer','GET',f'/api/tasks/{task}/reports/1')
        self.assertEqual(report['sections'][4]['scoring']['rows'],[])
        self.assertIn('缺少有效的已核验同口径报价',json.dumps(report,ensure_ascii=False))
        self.assertEqual(self.review(task,'approve',{'checked':True}).status_code,409)

    def test_scoring_verification_requires_reference_date_and_nonfuture_dates(self):
        from backend.domain.procurement_rules import Supplier
        metadata=fixtures.supplier_meta('A','A')
        metadata['scoring_evidence']={'identity':{'reference':'proof','verified_on':'2999-01-01'}}
        with self.assertRaises(ValueError):Supplier.model_validate(metadata)
        metadata['scoring_evidence']={'identity':{'verified_on':fixtures.TODAY}}
        with self.assertRaises(ValueError):Supplier.model_validate(metadata)

    def test_changing_facts_invalidates_unchanged_verification(self):
        self.route();ids=self.seed_equipment(count=1)
        doc=next(d for d in self.dash('proc')['kb'] if d['id']==ids[0])
        fields={key:doc[key] for key in ('kind','collection','title','tags','date','source','body','visibility','model_allowed','metadata','rev')}
        fields['metadata']['scoring_evidence']={'finance_payment':{'reference':'finance-proof','verified_on':fixtures.TODAY}}
        response=self.parsed('proc','PUT','/api/knowledge/'+ids[0],fields)
        fields['rev']=response['rev']
        fields['metadata']['financial_status']='信用评级B；资产负债率80%'
        response=self.parsed('proc','PUT','/api/knowledge/'+ids[0],fields)
        self.assertIn('finance_payment',response['verification_reset'])
        changed=next(d for d in self.dash('proc')['kb'] if d['id']==ids[0])
        self.assertIsNone(changed['metadata']['scoring_evidence']['finance_payment'])
