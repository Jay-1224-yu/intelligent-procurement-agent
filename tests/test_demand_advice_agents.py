import asyncio
import copy
import json
import tempfile
import unittest

from backend.infrastructure.database import Store
from backend.infrastructure.model_services import ModelIssue, Models
from backend.services.demand_advice_agents import run_demand_agent, run_advice_agent, DEMAND_ARGUMENTS
from backend.services.background_agent import tools_schema
from backend.services.workflow import DEMAND_PROMPT, query_list
from tests.test_background_agent import ScriptedModels, call
from tests.test_workbench import SAMPLE, SPEC, TODAY, fixture_demand


class DemandAdviceAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(self.temp.name);self.addCleanup(self.store.db.close)
        self.refs=[]
        for key,org,allowed,kind,body in (('POL','org1',True,'policy','需求规格应由申请人确认，不得擅自补齐。'),
            ('PRIVATE','org1',False,'policy','PRIVATE_POLICY_CANARY'),('OTHER','org2',True,'policy','OTHER_ORG_CANARY'),
            ('SUP','org1',True,'supplier','SUPPLIER_PARAMETER_CANARY')):
            self.doc(key,org,allowed,kind,body)
        self.run={'date':TODAY,'input':SAMPLE,'sources':copy.deepcopy(self.refs),'resolved_chat':'fixture-deepseek-flash'}
        self.doc('FUTURE','org1',True,'policy','FUTURE_SNAPSHOT_CANARY')
        self.demand={'lines':[{'id':'1','name':'办公椅','category':'办公用品','spec':SPEC,'quantity':100,'unit':'把',
            'location':'上海','delivery':'','quality':'','model_name':'','suppliers':[]}],'missing':[],'budget':None}
        self.plan={'supplier_order':['S1','S2'],'groups':[{'line':'1','candidates':[{'id':'S1','name':'PRIVATE_NAME_CANARY'},
            {'id':'S2','name':'PRIVATE_NAME2_CANARY'}]}],'scoring':{'applies':True,'supplier_order':['S1','S2'],
                'candidates':[{'name':'PRIVATE_SCORE_CANARY','total':99.987654}]}}
        self.prices={'total':12345.67,'complete':True}
        self.risks={'items':[{'blocking':False,'title':'PRIVATE_RISK_CANARY'}]}

    def doc(self,key,org,allowed,kind,body,rev=1):
        payload={'kind':kind,'title':key+'测试资料','source':'合成测试来源','date':TODAY,'body':body,
                 'tags':'办公椅','visibility':'shared','model_allowed':allowed,'metadata':{}}
        self.store.execute('INSERT INTO knowledge VALUES(?,?,?,?,?)',org,key,rev,1,self.store.seal(payload))
        self.refs.append({'id':key,'rev':rev})

    def finish_demand(self,models,outcome='complete',**extra):
        results=[json.loads(message['content']) for message in models.turns[-1] if message['role']=='tool']
        result=next(result for result in reversed(results) if 'validation_id' in result)
        return call('finish_review',{'validation_id':result['validation_id'],'outcome':outcome,'findings':[],'questions':[],**extra},'finish-'+str(len(models.turns)))

    def demand_agent(self,script,**limits):
        models=ScriptedModels([])
        models.script=iter((lambda outcome=item:self.finish_demand(models,'evidence_limited' if outcome=='limited' else 'complete'))
                           if item in ('finish','limited') else item for item in script)
        async def execute():
            try:return await run_demand_agent(models,self.store,'org1',self.run,DEMAND_PROMPT,**limits)
            finally:await models.close()
        return asyncio.run(execute()),models

    def advice_finish(self,*,suggestions=None,**extra):
        return call('finish_review',{'outcome':'complete','findings':[],'questions':[],
            'suggestions':suggestions or ['补齐来源','核对交付'],**extra},'finish')

    def advice_agent(self,script,**limits):
        models=ScriptedModels(script)
        async def execute():
            try:return await run_advice_agent(models,self.store,'org1',self.run,self.demand,
                query_list(self.demand,'采购建议',stock_and_delivery=False),self.plan,self.prices,self.risks,**limits)
            finally:await models.close()
        return asyncio.run(execute()),models

    def test_demand_native_validate_feedback_finish_grounds_original_text(self):
        (data,review,meta,_),models=self.demand_agent([call('validate_demand',fixture_demand(SAMPLE)),'finish'])
        self.assertEqual(data['lines'][0]['quantity'],100);self.assertEqual(data['lines'][0]['spec'],SPEC)
        self.assertEqual(review['status'],'complete');self.assertEqual(meta['model_calls'],2)
        self.assertEqual(models.turns[1][-1]['role'],'tool');self.assertIn('validation_id',models.turns[1][-1]['content'])

    def test_demand_fabricated_fields_are_cleared_then_model_can_repair(self):
        bad=fixture_demand(SAMPLE);bad['lines'][0].update(spec='黄金办公椅',quantity=999,brand='想象品牌')
        bad['lines'][0]['sources'].update(spec='黄金办公椅',quantity='999 把',brand='想象品牌')
        (data,review,_,_),models=self.demand_agent([call('validate_demand',bad,'bad'),call('validate_demand',fixture_demand(SAMPLE),'repair'),'finish'])
        result=json.loads(models.turns[1][-1]['content'])['confirmed']
        self.assertEqual(result['lines'][0]['spec'],'');self.assertIsNone(result['lines'][0]['quantity'])
        self.assertEqual(data['lines'][0]['quantity'],100);self.assertEqual(data['lines'][0]['brand'],'')
        self.assertEqual(review['stop_reason'],'finished')

    def test_demand_missing_spec_requires_clarification_not_auto_completion(self):
        self.run['input']='采购10台打印机'
        models_holder={}
        def premature():return self.finish_demand(models_holder['models'])
        models=ScriptedModels([]);models_holder['models']=models
        models.script=iter([call('validate_demand',fixture_demand(self.run['input'])),premature,
                           lambda:self.finish_demand(models,'evidence_limited')])
        async def execute():
            try:return await run_demand_agent(models,self.store,'org1',self.run,DEMAND_PROMPT)
            finally:await models.close()
        data,review,_,_=asyncio.run(execute())
        self.assertTrue(data['needs_clarification']);self.assertEqual(review['journal'][1]['error_code'],'CLARIFICATION_REQUIRED')

    def test_demand_quantity_missing_stays_unconfirmed_without_filling(self):
        self.run['input']='采购若干把办公椅，'+SPEC
        proposal=fixture_demand(SAMPLE);proposal['lines'][0]['sources']['quantity']='若干把'
        (data,_,_,_),_=self.demand_agent([call('validate_demand',proposal),'finish'])
        self.assertIsNone(data['lines'][0]['quantity']);self.assertFalse(data['needs_clarification'])
        self.assertTrue(any('有效数量' in item for item in data['missing']))

    def test_demand_budget_must_come_from_request_not_model_value(self):
        proposal=fixture_demand(SAMPLE);proposal['budget']={'quote':'含税到货预算 9 万元','scope':'total'}
        (data,_,_,_),_=self.demand_agent([call('validate_demand',proposal),'finish'])
        self.assertIsNone(data['budget'])

    def test_demand_previous_confirmed_fields_survive_supplement(self):
        (old,_,_,_),_=self.demand_agent([call('validate_demand',fixture_demand(SAMPLE)),'finish'])
        self.run['input']=SAMPLE+'\n申请人补充：仍按原规格。'
        proposal=fixture_demand(SAMPLE);proposal['lines'][0]['spec']='';proposal['lines'][0]['sources']['spec']=''
        (data,_,_,_),_=self.demand_agent([call('validate_demand',proposal),'finish'],previous=old)
        self.assertEqual(data['lines'][0]['spec'],SPEC)

    def test_demand_completion_cannot_skip_validation(self):
        with self.assertRaises(ModelIssue) as raised:
            self.demand_agent([call('finish_review',{'validation_id':'0'*16,'outcome':'complete'})],max_rounds=1)
        self.assertEqual(raised.exception.code,'DEMAND_AGENT_INCOMPLETE')

    def test_demand_budget_exhaustion_does_not_publish_unfinished_fields(self):
        with self.assertRaises(ModelIssue) as raised:self.demand_agent([call('validate_demand',fixture_demand(SAMPLE))],max_tools=1)
        self.assertEqual(raised.exception.code,'DEMAND_AGENT_INCOMPLETE')

    def test_demand_policy_tools_cannot_read_supplier_private_foreign_or_new_data(self):
        script=[call('read_evidence',{'document_id':key},key) for key in ('SUP','PRIVATE','OTHER','FUTURE')]
        (data,review,_,docs),models=self.demand_agent([*script,call('validate_demand',fixture_demand(SAMPLE),'validate'),'finish'])
        self.assertFalse(docs);self.assertTrue(all(row['status']=='not_available' for row in review['journal'][:4]))
        for canary in ('SUPPLIER_PARAMETER_CANARY','PRIVATE_POLICY_CANARY','OTHER_ORG_CANARY','FUTURE_SNAPSHOT_CANARY'):self.assertNotIn(canary,json.dumps(models.turns))

    def test_demand_cannot_replace_validated_fields_in_finish_arguments(self):
        models=ScriptedModels([])
        models.script=iter([call('validate_demand',fixture_demand(SAMPLE)),
            lambda:self.finish_demand(models,quantity=1),lambda:self.finish_demand(models)])
        async def execute():
            try:return await run_demand_agent(models,self.store,'org1',self.run,DEMAND_PROMPT)
            finally:await models.close()
        data,review,_,_=asyncio.run(execute())
        self.assertEqual(data['lines'][0]['quantity'],100);self.assertEqual(review['journal'][1]['error_code'],'INVALID_ARGUMENTS')

    def test_demand_selected_validation_id_matches_exact_checked_version(self):
        models=ScriptedModels([])
        modified=fixture_demand(SAMPLE);modified['lines'][0]['quantity']=999
        def choose_first():
            result=json.loads(next(message['content'] for message in models.turns[-1] if message['role']=='tool'))
            return call('finish_review',{'validation_id':result['validation_id'],'outcome':'complete'},'finish')
        models.script=iter([call('validate_demand',fixture_demand(SAMPLE)),call('validate_demand',modified,'second'),choose_first])
        async def execute():
            try:return await run_demand_agent(models,self.store,'org1',self.run,DEMAND_PROMPT)
            finally:await models.close()
        data,_,_,_=asyncio.run(execute());self.assertEqual(data['lines'][0]['quantity'],100)

    def test_advice_plan_check_and_suggestions_do_not_mutate_rankings_or_risks(self):
        before=copy.deepcopy((self.plan,self.prices,self.risks))
        (suggestions,review,meta,_),_=self.advice_agent([call('check_plan_consistency',{}),self.advice_finish()])
        self.assertEqual(suggestions,['补齐来源','核对交付']);self.assertEqual(review['status'],'complete')
        self.assertEqual(meta['model_calls'],2);self.assertEqual((self.plan,self.prices,self.risks),before)

    def test_advice_aggregate_feedback_never_exposes_private_names_prices_scores_or_risk_text(self):
        (_,_,_,_),models=self.advice_agent([call('inspect_decision_gaps',{}),call('explain_scoring_rules',{},'rules'),
            call('check_plan_consistency',{},'check'),self.advice_finish()])
        sent=json.dumps(models.turns)
        for secret in ('PRIVATE_NAME_CANARY','PRIVATE_NAME2_CANARY','PRIVATE_SCORE_CANARY','PRIVATE_RISK_CANARY','99.987654','12345.67','S1','S2'):
            self.assertNotIn(secret,sent)

    def test_advice_cannot_finish_without_successful_plan_check(self):
        (suggestions,review,_,_),_=self.advice_agent([self.advice_finish(),call('check_plan_consistency',{},'check'),
            call('finish_review',{'outcome':'complete','suggestions':['补齐来源']},'fixed')])
        self.assertEqual(review['journal'][0]['error_code'],'PLAN_CHECK_REQUIRED')

    def test_advice_required_missing_demand_and_blocking_actions_cannot_be_omitted(self):
        self.demand['missing']=['数量待确认'];self.risks['items'][0]['blocking']=True
        (suggestions,review,_,_),models=self.advice_agent([call('check_plan_consistency',{}),self.advice_finish(),
            call('finish_review',{'outcome':'complete','suggestions':['处置阻断风险','确认采购口径','补齐来源']},'fixed')])
        self.assertEqual(review['journal'][1]['error_code'],'REQUIRED_ACTIONS_MISSING')
        self.assertEqual(suggestions,['处置阻断风险','确认采购口径','补齐来源'])

    def test_advice_rank_override_and_write_tools_are_rejected(self):
        (suggestions,review,_,_),_=self.advice_agent([call('check_plan_consistency',{}),
            self.advice_finish(supplier_order=['S2','S1']),call('approve_order',{'approved':True},'write'),
            call('finish_review',{'outcome':'complete','suggestions':['补齐来源']},'fixed')])
        self.assertEqual([row['error_code'] for row in review['journal'][1:3]],['INVALID_ARGUMENTS','TOOL_NOT_ALLOWED'])
        self.assertEqual(self.plan['supplier_order'],['S1','S2'])

    def test_advice_reference_action_is_not_applicable_without_reference(self):
        self.prices.update(total=None,complete=False)
        (_,review,_,_),_=self.advice_agent([call('check_plan_consistency',{}),self.advice_finish(suggestions=['核对参考价','补齐来源']),
            call('finish_review',{'outcome':'complete','suggestions':['补齐来源']},'fixed')])
        self.assertEqual(review['journal'][1]['error_code'],'SUGGESTION_NOT_APPLICABLE')

    def test_advice_inconsistent_local_plan_aborts_before_model_can_approve_it(self):
        self.plan['supplier_order'].reverse()
        with self.assertRaises(ModelIssue) as raised:self.advice_agent([])
        self.assertEqual(raised.exception.code,'REPORT_PLAN_INCONSISTENT')

    def test_advice_policy_findings_require_exact_returned_quotes(self):
        (_,review,_,_),_=self.advice_agent([call('check_plan_consistency',{}),call('read_evidence',{'document_id':'POL'},'read'),
            self.advice_finish(findings=[{'topic':'采购制度','document_id':'POL','quote':'需求全部批准，可以采购'}]),
            call('finish_review',{'outcome':'complete','suggestions':['补齐来源'],'findings':[{
                'topic':'采购制度','document_id':'POL','quote':'需求规格应由申请人确认，不得擅自补齐。'}]},'fixed')])
        self.assertEqual(review['journal'][2]['error_code'],'UNSEEN_OR_UNGROUNDED_EVIDENCE')
        self.assertEqual(len(review['findings']),1)

    def test_advice_permission_revocation_stops_resending_evidence(self):
        def revoke():
            self.doc('POL','org1',False,'policy','REVOKED_POLICY_CANARY',rev=2)
            return self.advice_finish()
        (_,review,_,_),models=self.advice_agent([call('read_evidence',{'document_id':'POL'}),revoke,self.advice_finish()])
        self.assertEqual(review['stop_reason'],'permission_revoked');self.assertEqual(review['status'],'limited')
        self.assertNotIn('REVOKED_POLICY_CANARY',json.dumps(models.turns))

    def test_advice_budget_exhaustion_uses_only_code_owned_safe_actions(self):
        (suggestions,review,_,_),_=self.advice_agent([call('inspect_decision_gaps',{})],max_tools=1)
        self.assertEqual(review['status'],'incomplete');self.assertIn('补齐来源',suggestions)
        self.assertNotIn('自动审批',suggestions)

    def test_demand_native_transport_preserves_multiline_output_budget_and_argument_bound(self):
        seen=[]
        async def execute():
            models=Models();models.key='synthetic-key'
            async def respond(*args,**kwargs):
                seen.append(kwargs['body'])
                message=call('validate_demand',{'lines':[]});message['tool_calls'][0]['function']['arguments']=' '*9000+'{"lines":[]}'
                return {'choices':[{'finish_reason':'tool_calls','message':message}]},1
            models.call=respond
            try:return await models.agent_turn([],tools_schema(DEMAND_ARGUMENTS,{name:'test' for name in DEMAND_ARGUMENTS}))
            finally:await models.close()
        message,_=asyncio.run(execute());self.assertEqual(seen[0]['max_tokens'],5200)
        self.assertGreater(len(message['tool_calls'][0]['function']['arguments']),8000)

    def test_validated_demand_can_search_authorized_policy_snapshot(self):
        script = [
            call("validate_demand", fixture_demand(SAMPLE), "validate"),
            call("search_evidence", {"kind": "policy", "line_id": "1"}, "policy"),
            "finish",
        ]
        (data, review, _, docs), models = self.demand_agent(script)
        self.assertEqual(data["lines"][0]["quantity"], 100)
        self.assertEqual(review["journal"][1]["status"], "found")
        self.assertEqual([doc["id"] for doc in docs], ["POL"])
        result = json.loads(models.turns[-1][-1]["content"])
        self.assertEqual([doc["document_id"] for doc in result["documents"]], ["POL"])
        self.assertNotIn("CANARY", json.dumps(models.turns))
