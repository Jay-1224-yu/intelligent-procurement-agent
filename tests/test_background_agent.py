import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from backend.infrastructure.database import Store
from backend.infrastructure.model_services import Models, ModelIssue, lookup
from backend.services.background_agent import run_background_agent
from backend.services.workflow import query_list
from tests.test_workbench import FixtureModels, supplier_meta, SPEC, TODAY


def call(name,arguments,identifier='call-1'):
    return {'role':'assistant','content':None,'tool_calls':[{'id':identifier,'type':'function',
            'function':{'name':name,'arguments':json.dumps(arguments,ensure_ascii=False)}}]}


class ScriptedModels(FixtureModels):
    def __init__(self,script):
        super().__init__();self.script=iter(script);self.turns=[]
    async def agent_turn(self,messages,tools):
        self.turns.append(copy.deepcopy(messages))
        result=next(self.script)
        if callable(result):result=result()
        if asyncio.iscoroutine(result):result=await result
        if isinstance(result,tuple):return result
        return result,{'model':'fixture-deepseek-flash','attempts':1,'usage':{'total_tokens':10}}


class BackgroundAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(self.temp.name);self.addCleanup(self.store.db.close)
        self.doc('PUBLIC','org1',True,'公司经营状态存续，资质有效期未提供，请核对原始凭证。')
        self.doc('PRIVATE','org1',False,'PRIVATE_CANARY_DO_NOT_SEND')
        self.doc('OTHER','org2',True,'OTHER_ORG_CANARY_DO_NOT_SEND')
        self.doc('FUTURE','org1',True,'SNAPSHOT_CANARY_DO_NOT_SEND')
        self.run={'date':TODAY,'sources':[{'id':key,'rev':1} for key in ('PUBLIC','PRIVATE','OTHER')],
                  'resolved_chat':'fixture-deepseek-flash'}
        self.demand={'lines':[{'id':'1','name':'办公椅','category':'办公用品','spec':SPEC,'quantity':100,'unit':'把',
             'location':'上海','delivery':'','quality':'','model_name':'','suppliers':[]}]}
        self.queries=query_list(self.demand,'背景核查',stock_and_delivery=False)
        self.queries[0]['required_spec']=SPEC

    def doc(self,identifier,org,allowed,body,rev=1):
        payload={'kind':'supplier','title':'公开资料'+identifier,'source':'测试凭证','date':TODAY,
                 'body':body,'tags':'办公椅','visibility':'shared','model_allowed':allowed,
                 'metadata':supplier_meta(identifier,identifier)}
        self.store.execute('INSERT INTO knowledge VALUES(?,?,?,?,?)',org,identifier,rev,1,self.store.seal(payload))

    def run_agent(self,script,**kwargs):
        models=ScriptedModels(script)
        async def execute():
            try:
                return await run_background_agent(models,self.store,'org1',self.run,self.demand,self.queries,
                    check_queries=query_list(self.demand,'约束'),**kwargs)
            finally:await models.close()
        result=asyncio.run(execute())
        return result,models

    def finish(self,outcome='complete',findings=None,identifier='finish'):
        return call('finish_review',{'outcome':outcome,'findings':findings or [],'questions':['补齐资质有效期']},identifier)

    def test_model_selects_search_read_then_finish_with_feedback_and_exact_citation(self):
        quote='资质有效期未提供，请核对原始凭证。'
        script=[call('search_evidence',{'line_id':'1','query':'核对资质'},'search'),
                call('read_evidence',{'document_id':'PUBLIC'},'read'),
                self.finish(findings=[{'topic':'资质有效期','document_id':'PUBLIC','quote':quote}])]
        (review,meta,docs),models=self.run_agent(script)
        self.assertEqual(review['status'],'complete')
        self.assertEqual([entry['tool'] for entry in review['journal']],['search_evidence','read_evidence','finish_review'])
        self.assertEqual(review['findings'][0]['quote'],quote)
        self.assertEqual(meta['model_calls'],3);self.assertEqual(meta['usage']['total_tokens'],30)
        self.assertEqual([doc['id'] for doc in docs],['PUBLIC'])
        self.assertEqual(models.turns[1][-1]['role'],'tool')
        self.assertEqual(models.turns[1][-1]['tool_call_id'],'search')
        self.assertIn('PUBLIC',models.turns[1][-1]['content'])

    def test_private_other_org_and_snapshot_outside_documents_never_leave_server(self):
        script=[call('read_evidence',{'document_id':key},key) for key in ('PRIVATE','OTHER','FUTURE')]
        script.append(self.finish('evidence_limited'))
        (review,_,docs),models=self.run_agent(script)
        self.assertEqual(review['status'],'limited');self.assertEqual(docs,[])
        for canary in ('PRIVATE_CANARY','OTHER_ORG_CANARY','SNAPSHOT_CANARY'):
            self.assertNotIn(canary,json.dumps(models.turns))
        self.assertTrue(all(row['status']=='not_available' for row in review['journal'][:3]))

    def test_revocation_overrides_frozen_external_permission(self):
        def revoke():
            self.doc('PUBLIC','org1',False,'REVOKED_NEW_SECRET',rev=2)
            return call('read_evidence',{'document_id':'PUBLIC'},'read2')
        (review,_,_),models=self.run_agent([call('read_evidence',{'document_id':'PUBLIC'}),revoke,
            self.finish('evidence_limited')])
        self.assertEqual(len(review['journal']),1)
        self.assertEqual((review['status'],review['stop_reason']),('limited','permission_revoked'))
        self.assertNotIn('REVOKED_NEW_SECRET',json.dumps(models.turns))

    def test_fabricated_quote_and_unseen_document_are_rejected(self):
        bad={'topic':'主体登记','document_id':'PUBLIC','quote':'并不存在的已完成外部工商核验'}
        (review,_,_),models=self.run_agent([call('inspect_evidence_gaps',{'line_id':'1'}),
             self.finish(findings=[bad],identifier='bad'),self.finish('evidence_limited')])
        self.assertEqual(review['journal'][1]['status'],'rejected')
        self.assertEqual(review['findings'],[])
        self.assertIn('UNSEEN_OR_UNGROUNDED_EVIDENCE',models.turns[-1][-1]['content'])

    def test_finish_cannot_skip_observation_and_unknown_tools_cannot_write(self):
        before=self.store.one('SELECT count(*) AS n FROM knowledge')['n']
        (review,_,_),_=self.run_agent([self.finish(identifier='premature'),
            call('execute_sql',{'sql':'DROP DATABASE procurement_ai'},'sql'),
            call('inspect_evidence_gaps',{'line_id':'1'},'inspect'),self.finish()])
        self.assertEqual([row['status'] for row in review['journal'][:2]],['rejected','rejected'])
        self.assertEqual(self.store.one('SELECT count(*) AS n FROM knowledge')['n'],before)

    def test_invalid_arguments_and_out_of_scope_lines_return_feedback(self):
        (review,_,_),models=self.run_agent([call('read_evidence',{'document_id':'PUBLIC','url':'https://example.invalid'},'bad'),
            call('inspect_evidence_gaps',{'line_id':'99'},'line'),call('inspect_evidence_gaps',{'line_id':'1'},'ok'),self.finish()])
        self.assertEqual([row['status'] for row in review['journal'][:2]],['rejected','rejected'])
        self.assertIn('LINE_OUT_OF_SCOPE',models.turns[2][-1]['content'])

    def test_repeated_actions_use_cache_and_stop_incomplete(self):
        script=[call('search_evidence',{'line_id':'1'},f'search-{i}') for i in range(3)]
        with mock.patch('backend.services.background_agent.lookup',wraps=lookup) as search:
            (review,_,_),_=self.run_agent(script)
        self.assertEqual(search.await_count,1)
        self.assertEqual((review['status'],review['stop_reason']),('incomplete','repeated_action'))

    def test_round_and_tool_limits_do_not_claim_success(self):
        (review,_,_),_=self.run_agent([call('inspect_evidence_gaps',{'line_id':'1'})],max_rounds=1)
        self.assertEqual(review['stop_reason'],'round_limit');self.assertEqual(review['status'],'incomplete')
        (review,_,_),_=self.run_agent([call('inspect_evidence_gaps',{'line_id':'1'})],max_tools=1)
        self.assertEqual(review['stop_reason'],'tool_limit')

    def test_timeout_retains_partial_journal(self):
        # Expire the real asyncio timeout on turn two, after the first tool has
        # returned. A wall-clock race here loses the journal on slower runners.
        deadline = None

        def capture_timeout(seconds):
            nonlocal deadline
            deadline = asyncio.timeout(seconds)
            return deadline

        async def stall():
            deadline.reschedule(asyncio.get_running_loop().time())
            await asyncio.Event().wait()

        with mock.patch('backend.services.background_agent.asyncio', wraps=asyncio) as clock:
            clock.timeout.side_effect = capture_timeout
            (review,meta,_),_=self.run_agent([call('inspect_evidence_gaps',{'line_id':'1'}),stall],seconds=10)
        self.assertTrue(deadline.expired())
        self.assertEqual((review['status'],review['stop_reason']),('incomplete','time_limit'))
        self.assertEqual(meta['model_calls'],1);self.assertEqual(len(review['journal']),1)
        self.assertEqual(review['journal'][0]['tool'], 'inspect_evidence_gaps')

    def test_model_change_aborts_before_new_tool_execution(self):
        changed=(call('read_evidence',{'document_id':'PUBLIC'},'changed'),{'model':'different-model','attempts':1,'usage':{}})
        with self.assertRaises(ModelIssue) as raised:
            self.run_agent([call('inspect_evidence_gaps',{'line_id':'1'}),changed])
        self.assertEqual(raised.exception.code,'CHAT_MODEL_CHANGED')


class NativeToolProtocolTests(unittest.TestCase):
    def test_native_request_and_response_keep_tool_protocol(self):
        seen=[]
        async def transport(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200,json={'choices':[{'finish_reason':'tool_calls','message':
                call('inspect_evidence_gaps',{'line_id':'1'})}], 'model':'deepseek-flash','usage':{'total_tokens':21}})
        async def execute():
            model=Models();model.key='synthetic-key'
            await model.remote.aclose()
            model.remote=httpx.AsyncClient(transport=httpx.MockTransport(transport))
            try:
                return await model.agent_turn([{'role':'system','content':'test'},{'role':'tool','tool_call_id':'earlier','content':'result'}],
                    [{'type':'function','function':{'name':'inspect_evidence_gaps','parameters':{'type':'object'}}}])
            finally:await model.close()
        message,meta=asyncio.run(execute())
        self.assertEqual(message['tool_calls'][0]['function']['name'],'inspect_evidence_gaps')
        self.assertEqual(seen[0]['messages'][-1]['tool_call_id'],'earlier')
        self.assertEqual(seen[0]['thinking'],{'type':'disabled'})
        self.assertNotIn('response_format',seen[0]);self.assertIn('tools',seen[0])
        self.assertEqual(meta['usage']['total_tokens'],21)

    def test_truncated_native_reply_is_not_executed(self):
        async def execute():
            model=Models();model.key='synthetic-key'
            async def result(*args,**kwargs):
                return {'choices':[{'finish_reason':'length','message':{'content':'truncated'}}]},1
            model.call=result
            try:await model.agent_turn([],[])
            finally:await model.close()
        with self.assertRaises(ModelIssue) as raised:asyncio.run(execute())
        self.assertEqual(raised.exception.code,'DEEPSEEK_AGENT_SCHEMA')
