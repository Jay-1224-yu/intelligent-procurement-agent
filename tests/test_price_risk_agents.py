import asyncio
import json
import tempfile
import unittest

from backend.domain.procurement_rules import Price, Rule, Supplier
from backend.infrastructure.database import Store
from backend.services.price_risk_agents import run_price_agent, run_risk_agent
from backend.services.workflow import query_list
from tests.test_background_agent import ScriptedModels, call
from tests.test_workbench import SPEC, TODAY, price_meta, supplier_meta


class PriceRiskAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(self.temp.name);self.addCleanup(self.store.db.close)
        self.refs=[]
        self.demand={'lines':[{'id':'1','name':'办公椅','category':'办公用品','spec':SPEC,'quantity':100,'unit':'把',
            'location':'上海','delivery':'','quality':'','model_name':'','suppliers':[]}],'budget':None}
        for key,amount in (('A',100),('B',200),('C',300)):
            self.doc('Q'+key,'price',price_meta(key,amount),'报价税运费已注明，可按数量档核对。')
        self.doc('S1','supplier',supplier_meta('A','A'),'资质与交付仍需核对原始凭证。')
        self.doc('S2','supplier',supplier_meta('A','A',qualification='invalid'),'本份资料记载资质无效，待人审。')
        self.doc('S3','supplier',supplier_meta('B','B'),'另一供应商的主体资料。')
        self.doc('R1','risk',{'trigger':'invalid_qualification','blocking':True,'clearance':True,'action':'核查原始资质凭证'},'资质不符合要求时，提交原件复核。')
        self.doc('PRIVATE','price',price_meta('D',99999),'PRIVATE_PRICE_CANARY',allowed=False)
        self.doc('OTHER','price',price_meta('E',88888),'OTHER_ORG_CANARY',org='org2')
        self.run={'date':TODAY,'sources':list(self.refs),'resolved_chat':'fixture-deepseek-flash'}
        self.doc('FUTURE','price',price_meta('F',77777),'FUTURE_SNAPSHOT_CANARY')

    def doc(self,key,kind,meta,body,*,allowed=True,org='org1',rev=1):
        model={'supplier':Supplier,'price':Price,'risk':Rule}[kind]
        payload={'kind':kind,'title':key+'测试凭证','source':'合成测试资料','date':TODAY,'body':body,
                 'tags':'办公椅','visibility':'shared','model_allowed':allowed,'metadata':model.model_validate(meta).model_dump(mode='json')}
        self.store.execute('INSERT INTO knowledge VALUES(?,?,?,?,?)',org,key,rev,1,self.store.seal(payload))
        self.refs.append({'id':key,'rev':rev})

    def finish(self,role='price',*,outcome='complete',findings=None,identifier='finish'):
        return call('finish_review',{'outcome':outcome,'findings':findings or [],
            'questions':['核对税运费' if role=='price' else '核对资质']},identifier)

    def execute(self,script,role='price',**limits):
        models=ScriptedModels(script)
        queries=query_list(self.demand,'报价风险核查',stock_and_delivery=False)
        if hasattr(self,'supplier_ids'):queries[0]['supplier_ids']=self.supplier_ids
        async def run():
            try:return await (run_price_agent if role=='price' else run_risk_agent)(models,self.store,'org1',self.run,self.demand,queries,**limits)
            finally:await models.close()
        return asyncio.run(run()),models

    def test_price_chooses_calculation_then_compare_with_native_feedback(self):
        (review,meta,docs),models=self.execute([call('calculate_quote',{'line_id':'1','document_id':'QA'}),
            call('compare_quotes',{'line_id':'1'},'compare'),self.finish(findings=[{
                'topic':'税运费','document_id':'QA','quote':'报价税运费已注明，可按数量档核对。'}])])
        self.assertEqual(review['status'],'complete');self.assertEqual(meta['model_calls'],3)
        first=json.loads(models.turns[1][-1]['content']);comparison=json.loads(models.turns[2][-1]['content'])
        self.assertEqual(first['records'][0]['normalized_unit_price'],100)
        self.assertEqual(comparison['count'],3);self.assertEqual(comparison['reference'],200)
        self.assertEqual({d['id'] for d in docs},{'QA','QB','QC'})

    def test_price_calculation_uses_tax_fx_unit_and_freight_from_pinned_record(self):
        self.doc('USD','price',price_meta('USD',100,currency='USD',unit='箱',units_per_quote=2,
            tax_included=False,tax_rate=.13,freight_mode='separate',freight=20,fx=7,fx_date=TODAY,fx_source='测试汇率'),
            '每箱2把，未税100美元，运费20美元。')
        self.run['sources'].append({'id':'USD','rev':1})
        (_,_,_),models=self.execute([call('calculate_quote',{'line_id':'1','document_id':'USD'}),self.finish()])
        self.assertEqual(json.loads(models.turns[1][-1]['content'])['records'][0]['normalized_unit_price'],396.9)

    def test_invalid_quotes_remain_excluded(self):
        self.doc('PENDING','price',price_meta('P',1,verification='pending'),'报价等待核验。')
        self.run['sources'].append({'id':'PENDING','rev':1})
        (_,_,_),models=self.execute([call('calculate_quote',{'line_id':'1','document_id':'PENDING'}),self.finish()])
        row=json.loads(models.turns[1][-1]['content'])['records'][0]
        self.assertIsNone(row['normalized_unit_price']);self.assertIn('待核验',row['exclusion'])

    def test_authorized_subset_does_not_include_private_foreign_or_new_documents(self):
        script=[call('calculate_quote',{'line_id':'1','document_id':key},key) for key in ('PRIVATE','OTHER','FUTURE')]
        (review,_,docs),models=self.execute([*script,call('compare_quotes',{'line_id':'1'},'compare'),self.finish()])
        self.assertTrue(all(row['error_code']=='DOCUMENT_OUT_OF_SCOPE' for row in review['journal'][:3]))
        self.assertEqual({d['id'] for d in docs},{'QA','QB','QC'})
        for canary in ('PRIVATE_PRICE_CANARY','OTHER_ORG_CANARY','FUTURE_SNAPSHOT_CANARY','99999','88888','77777'):
            self.assertNotIn(canary,json.dumps(models.turns))

    def test_model_cannot_supply_amount_or_override_calculation(self):
        (review,_,_),_=self.execute([call('calculate_quote',{'line_id':'1','document_id':'QA','amount':1}),
            call('inspect_quote_gaps',{'line_id':'1'},'inspect'),self.finish()])
        self.assertEqual(review['journal'][0]['error_code'],'INVALID_ARGUMENTS')

    def test_price_candidate_and_line_scope_are_enforced(self):
        self.supplier_ids=['A']
        (review,_,docs),models=self.execute([call('calculate_quote',{'line_id':'1','document_id':'QB'}),
            call('compare_quotes',{'line_id':'99'},'wrong'),call('compare_quotes',{'line_id':'1'},'valid'),self.finish()])
        self.assertEqual(review['journal'][0]['error_code'],'DOCUMENT_OUT_OF_SCOPE')
        self.assertEqual(review['journal'][1]['error_code'],'LINE_OUT_OF_SCOPE')
        self.assertEqual([doc['id'] for doc in docs],['QA'])
        self.assertIsNone(json.loads(models.turns[3][-1]['content'])['reference'])

    def test_price_cannot_claim_complete_without_a_quote(self):
        (review,_,_),_=self.execute([call('read_evidence',{'document_id':'R1'}),self.finish(identifier='bad'),
            self.finish(outcome='evidence_limited')])
        self.assertEqual(review['journal'][1]['error_code'],'PRICE_EVIDENCE_REQUIRED')
        self.assertEqual(review['status'],'limited')

    def test_price_fabricated_quote_is_rejected(self):
        (review,_,_),_=self.execute([call('compare_quotes',{'line_id':'1'}),self.finish(identifier='bad',findings=[
            {'topic':'报价比较','document_id':'QA','quote':'模型伪造了一个最低报价'}]),self.finish(outcome='evidence_limited')])
        self.assertEqual(review['journal'][1]['error_code'],'UNSEEN_OR_UNGROUNDED_EVIDENCE')
        self.assertFalse(review['findings'])

    def test_revoked_price_is_not_reused_or_resent(self):
        def revoke():
            self.doc('QA','price',price_meta('A',44444),'REVOKED_SECRET',allowed=False,rev=2)
            return call('compare_quotes',{'line_id':'1'},'again')
        (review,_,_),models=self.execute([call('compare_quotes',{'line_id':'1'}),revoke,self.finish()])
        self.assertEqual(review['stop_reason'],'permission_revoked')
        self.assertNotIn('REVOKED_SECRET',json.dumps(models.turns))

    def test_all_invalid_quotes_are_reported_together_for_one_round_correction(self):
        (review,_,_),models=self.execute([call('compare_quotes',{'line_id':'1'}),self.finish(identifier='bad',findings=[
            {'topic':'税运费','document_id':'QA','quote':'错误引用第一个金额'},
            {'topic':'数量档','document_id':'QB','quote':'错误引用第二个数量'}]),self.finish(outcome='evidence_limited')])
        self.assertEqual([row['index'] for row in review['journal'][1]['invalid_findings']],[0,1])
        self.assertEqual(review['stop_reason'],'finished');self.assertEqual(review['tool_calls'],3)
        self.assertIn('findings可以为空',models.turns[-1][-1]['content'])

    def test_risk_compares_same_entity_and_checks_rule_read_only(self):
        before=self.store.one('SELECT count(*) AS n FROM knowledge')['n']
        (review,_,_),models=self.execute([call('compare_evidence',{'line_id':'1','document_ids':['S1','S2']}),
            call('check_rule',{'line_id':'1','rule_document_id':'R1','subject_document_id':'S2'},'rule'),
            self.finish('risk',findings=[{'topic':'资质有效期','document_id':'S2','quote':'本份资料记载资质无效，待人审。'}])],role='risk')
        self.assertEqual(json.loads(models.turns[1][-1]['content'])['outcome'],'conflict')
        result=json.loads(models.turns[2][-1]['content'])
        self.assertEqual(result['outcome'],'match');self.assertTrue(result['configured_blocking'])
        self.assertEqual(review['status'],'complete');self.assertEqual(self.store.one('SELECT count(*) AS n FROM knowledge')['n'],before)

    def test_risk_different_entities_are_not_source_conflicts(self):
        (_,_,_),models=self.execute([call('compare_evidence',{'line_id':'1','document_ids':['S1','S3']}),self.finish('risk')],role='risk')
        self.assertEqual(json.loads(models.turns[1][-1]['content'])['outcome'],'different_entities')

    def test_risk_unknown_qualification_is_not_reported_as_no_match(self):
        self.doc('UNKNOWN','supplier',supplier_meta('U','U',qualification='unknown'),'资质未提供。')
        self.run['sources'].append({'id':'UNKNOWN','rev':1})
        (_,_,_),models=self.execute([call('check_rule',{'line_id':'1','rule_document_id':'R1','subject_document_id':'UNKNOWN'}),self.finish('risk')],role='risk')
        self.assertEqual(json.loads(models.turns[1][-1]['content'])['outcome'],'unknown')

    def test_risk_budget_and_single_source_rules_require_full_local_scope(self):
        for trigger in ('budget_over','single_source','price_gap'):
            with self.subTest(trigger=trigger):
                key='R-'+trigger
                self.doc(key,'risk',{'trigger':trigger,'action':'核对完整资料'},'需要按完整资料复核。')
                self.run['sources'].append({'id':key,'rev':1})
                (_,_,_),models=self.execute([call('check_rule',{'line_id':'1','rule_document_id':key,'subject_document_id':'QA'}),self.finish('risk')],role='risk')
                self.assertEqual(json.loads(models.turns[1][-1]['content'])['outcome'],'unknown')

    def test_risk_rule_category_mismatch_is_not_applied(self):
        self.doc('R-OTHER','risk',{'trigger':'invalid_qualification','match':'食品','action':'核查食品资质'},'仅限食品品类。')
        self.run['sources'].append({'id':'R-OTHER','rev':1})
        (_,_,_),models=self.execute([call('check_rule',{'line_id':'1','rule_document_id':'R-OTHER','subject_document_id':'S2'}),self.finish('risk')],role='risk')
        self.assertEqual(json.loads(models.turns[1][-1]['content'])['outcome'],'not_applicable')

    def test_risk_invalid_subject_rule_and_duplicates_are_rejected(self):
        (review,_,_),_=self.execute([call('compare_evidence',{'line_id':'1','document_ids':['S1','S1']}),
            call('check_rule',{'line_id':'1','rule_document_id':'S1','subject_document_id':'S2'},'bad-rule'),
            call('check_rule',{'line_id':'1','rule_document_id':'R1','subject_document_id':'PRIVATE'},'private'),
            call('inspect_risk_gaps',{'line_id':'1'},'valid'),self.finish('risk')],role='risk')
        self.assertEqual([r['error_code'] for r in review['journal'][:3]],['DISTINCT_DOCUMENTS_REQUIRED','RULE_NOT_AVAILABLE','DOCUMENT_OUT_OF_SCOPE'])

    def test_risk_write_tool_and_fake_clearance_arguments_are_denied(self):
        (review,_,_),_=self.execute([call('clear_risk',{'id':'R1'}),
            call('check_rule',{'line_id':'1','rule_document_id':'R1','subject_document_id':'S2','clearance':True},'override'),
            call('inspect_risk_gaps',{'line_id':'1'},'valid'),self.finish('risk')],role='risk')
        self.assertEqual(review['journal'][0]['error_code'],'TOOL_NOT_ALLOWED')
        self.assertEqual(review['journal'][1]['error_code'],'INVALID_ARGUMENTS')

    def test_both_agents_repeat_budget_stops_instead_of_unbounded_calls(self):
        for role,name in (('price','inspect_quote_gaps'),('risk','inspect_risk_gaps')):
            with self.subTest(role=role):
                (review,_,_),_=self.execute([call(name,{'line_id':'1'},str(n)) for n in range(3)],role=role)
                self.assertEqual(review['stop_reason'],'repeated_action');self.assertEqual(review['tool_calls'],3)

    def test_agent_profiles_enforce_different_question_whitelists(self):
        (review,_,_),_=self.execute([call('inspect_quote_gaps',{'line_id':'1'}),self.finish('risk',identifier='wrong'),self.finish()])
        self.assertEqual(review['journal'][1]['error_code'],'INVALID_ARGUMENTS')

    def test_risk_tools_never_return_private_or_foreign_evidence(self):
        (review,_,_),models=self.execute([call('read_evidence',{'document_id':'PRIVATE'}),
            call('compare_evidence',{'line_id':'1','document_ids':['QA','OTHER']},'foreign'),
            call('inspect_risk_gaps',{'line_id':'1'},'inspect'),self.finish('risk')],role='risk')
        self.assertEqual(review['journal'][0]['status'],'not_available')
        for canary in ('PRIVATE_PRICE_CANARY','OTHER_ORG_CANARY'):self.assertNotIn(canary,json.dumps(models.turns))
