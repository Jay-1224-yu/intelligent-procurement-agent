"""Query budgets and view equivalence for the workbench batch reader."""

import unittest
from unittest import mock

from tests import test_workbench as fixtures


class WorkbenchReadTests(unittest.TestCase):
    setUp = fixtures.WorkbenchTests.setUp
    call = fixtures.WorkbenchTests.call
    good = fixtures.WorkbenchTests.good
    parsed = fixtures.WorkbenchTests.parsed
    dash = fixtures.WorkbenchTests.dash
    route = fixtures.WorkbenchTests.route
    submit = fixtures.WorkbenchTests.submit
    node = fixtures.WorkbenchTests.node
    approve = fixtures.WorkbenchTests.approve
    review = fixtures.WorkbenchTests.review
    action = fixtures.WorkbenchTests.action
    doc = fixtures.WorkbenchTests.doc
    seed = fixtures.WorkbenchTests.seed

    def measured(self,account):
        async def capture():
            store=self.client.app.state.store
            user=store.one("SELECT id,org,role,name FROM accounts WHERE id=?",account)
            with mock.patch.object(store,"execute",wraps=store.execute) as statements:
                payload=self.client.app.state.core.dashboard(user)
            return payload,statements.call_count
        return self.client.portal.call(capture)

    def test_knowledge_reads_do_not_issue_one_query_per_document(self):
        _,before=self.measured("buyer")
        for n in range(30):
            self.doc("policy",{},f"制度{n}",visibility="admin" if n%3==0 else "shared")
        buyer,after=self.measured("buyer")
        admin,admin_queries=self.measured("admin")
        self.assertEqual(after,before)
        self.assertEqual(len(buyer["kb"]),20)
        self.assertEqual(len(admin["kb"]),30)
        self.assertLessEqual(admin_queries,12)

    def test_task_reads_stay_batched_as_the_queue_grows(self):
        self.route();self.seed()
        self.submit(key="first");self.node()
        _,before=self.measured("buyer")
        for n in range(5):
            self.submit(key=f"task-{n}");self.node()
        buyer,after=self.measured("buyer")
        leader,leader_queries=self.measured("review")
        self.assertEqual(len(buyer["tasks"]),6)
        self.assertEqual(after,before)
        self.assertLessEqual(after,12)
        self.assertEqual(sum(t["canReview"] for t in leader["tasks"]),6)
        self.assertLessEqual(leader_queries,12)
        self.assertEqual(self.dash("finance")["tasks"],[])

    def test_batched_views_match_individual_views_across_roles_and_batch_boundaries(self):
        self.route();self.seed()
        approved=self.submit(key="approved");self.node();self.approve(approved)
        path=f"/api/tasks/{approved}/purchase"
        self.good("proc","POST",path+"/claim",{"revision":0})
        self.good("buyer","POST",path+"/question",{"note":"请确认交期"})
        self.good("proc","POST",path+"/progress",{"revision":1,"status":"processing","note":"处理中"})
        self.submit(key="pending");self.node()
        self.submit(fixtures.PRINTER_REQUEST,key="clarify");self.node()
        revised=self.submit(key="revised");self.node()
        self.assertEqual(self.action(revised,"withdraw",{"version":1}).status_code,200)
        self.assertEqual(self.action(revised,"resubmit",{"raw":fixtures.SAMPLE}).status_code,200)
        self.node()
        async def compare():
            store=self.client.app.state.store;core=self.client.app.state.core
            for account in ("buyer","other","review","review2","finance","proc","admin","manager","outside"):
                user=store.one("SELECT id,org,role,name FROM accounts WHERE id=?",account)
                rows=store.many("SELECT * FROM tasks WHERE org=? AND state!='deleted' ORDER BY seq DESC",user["org"])
                expected=[view for row in rows if (view:=core.task_data(user,row))]
                with mock.patch("backend.services.workbench.BATCH_SIZE",2):
                    actual=core.dashboard(user)
                self.assertEqual(actual["tasks"],expected,account)
        self.client.portal.call(compare)

    def test_next_read_sees_reassignment_knowledge_changes_and_purchase_progress(self):
        self.route();sources=self.seed()
        task=self.submit();self.node()
        self.assertTrue(self.dash("review")["tasks"][0]["canReview"])
        self.good("admin","PATCH","/api/accounts/review",{"role":"leader","active":False})
        self.assertIsNone(self.dash("buyer")["tasks"][0]["approvalSteps"][0]["assignee"])
        self.good("admin","PUT","/api/approval-settings",{"stage":"leader","scope":"buyer","account":"review2"})
        self.approve(task,leader="review2")
        before=self.dash("buyer")["tasks"][0]
        self.assertEqual(before["purchase"]["status"],"queued")
        self.good("proc","POST",f"/api/tasks/{task}/purchase/progress",{"revision":0,"status":"processing","note":"刚更新的采购进度"})
        after=self.dash("buyer")["tasks"][0]
        self.assertEqual(after["purchase"]["status"],"processing")
        self.assertEqual(after["purchase"]["events"][-1]["note"],"刚更新的采购进度")
        self.good("proc","POST",f"/api/knowledge/{sources['A']}/state",{"rev":1,"active":False})
        self.assertNotIn(sources["A"],{d["id"] for d in self.dash("buyer")["kb"]})
        self.good("proc","DELETE",f"/api/knowledge/{sources['B']}?rev=1",{"confirmed":True})
        self.assertNotIn(sources["B"],{d["id"] for d in self.dash("admin")["kb"]})


if __name__=="__main__":
    unittest.main()
