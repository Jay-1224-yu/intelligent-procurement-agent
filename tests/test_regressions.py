"""Regressions reproduced during the December procurement workflow audit."""

import asyncio
import re
import unittest
from pathlib import Path
from unittest import mock

from tests import test_workbench as fixtures
from backend.domain.procurement_rules import Price, calculate_prices
from backend.domain.supplier_terms import supports_service
from backend.infrastructure.model_services import specification_match
from backend.services.workflow import background_registrations
from backend.services.markdown_knowledge import import_markdown
from backend.infrastructure.database import Issue, Store


class ProcurementRegressionTests(unittest.TestCase):
    setUp = fixtures.WorkbenchTests.setUp
    call = fixtures.WorkbenchTests.call
    good = fixtures.WorkbenchTests.good
    parsed = fixtures.WorkbenchTests.parsed
    dash = fixtures.WorkbenchTests.dash
    route = fixtures.WorkbenchTests.route
    submit = fixtures.WorkbenchTests.submit
    action = fixtures.WorkbenchTests.action
    review = fixtures.WorkbenchTests.review
    approve = fixtures.WorkbenchTests.approve
    node = fixtures.WorkbenchTests.node
    doc = fixtures.WorkbenchTests.doc
    seed = fixtures.WorkbenchTests.seed

    def test_prices_accept_equivalent_wording_and_additional_features(self):
        examples = [
            ("黑白A4激光打印机，支持自动双面及有线网络", "黑白A4激光打印，支持自动双面及有线网络"),
            ("14英寸,16GB内存,512GB固态硬盘,支持无线网络",
             "14英寸笔记本电脑，16GB内存，512GB固态硬盘，支持无线网络、蓝牙及高清摄像头"),
        ]
        for requested, offered in examples:
            with self.subTest(requested=requested):
                hits=[]
                for name, amount in (("A",300),("B",320),("C",340)):
                    meta=Price.model_validate(fixtures.price_meta(name,amount,spec=offered)).model_dump(mode="json")
                    hits.append({"metadata":meta,"date":fixtures.TODAY,"score":1,"body":"","id":name})
                demand={"lines":[{"id":"1","name":"办公椅","spec":requested,"unit":"把","quantity":100}],"budget":None}
                prices=calculate_prices(demand,{"hits":[hits]},fixtures.TODAY)
                self.assertEqual(prices["lines"][0]["count"],3)
                self.assertEqual(prices["lines"][0]["reference"],320)
                self.assertEqual(prices["total"],32000)
        for offered in ("114英寸，16GB内存，512GB固态硬盘，支持无线网络",
                        "14英寸，116GB内存，512GB固态硬盘，支持无线网络",
                        "14英寸，16GB内存，256GB固态硬盘，支持无线网络",
                        "14英寸，16GB内存，512GB固态硬盘，不支持无线网络"):
            self.assertFalse(specification_match(examples[1][0],offered),offered)

    def test_negative_or_unconfirmed_service_cannot_be_approved(self):
        self.route()
        for name in ("A","B","C"):
            self.doc("supplier",{**fixtures.supplier_meta(name,name),"service_terms":"不提供上门安装，仅远程指导"},"供应商"+name)
            self.doc("price",fixtures.price_meta(name,320),"报价"+name)
        task=self.submit(fixtures.SAMPLE+"需要上门安装。")
        self.node()
        row=self.dash("buyer")["tasks"][0]
        self.assertTrue(row["versions"][0]["blocking"])
        response=self.review(task,"approve",{"checked":True})
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json()["code"],"SOURCING_GAP")
        for text in ("上门安装不提供", "暂不支持上门安装", "提供上门安装；上门安装待确认",
                     "不提供上门安装及驱动配置", "上门安装另议", "不承诺上门安装", "无上门安装", "上门安装：否"):
            self.assertFalse(supports_service(text,"上门安装"),text)
        self.assertFalse(supports_service("不提供上门安装及驱动配置","驱动配置"))
        self.assertTrue(supports_service("提供上门安装及驱动配置","驱动配置"))
        self.assertTrue(supports_service("不提供上门安装，提供上门维修","上门售后"))

    def test_new_documents_cannot_reuse_another_company_code(self):
        self.doc("supplier",fixtures.supplier_meta("甲公司","A"),"甲公司")
        payload={"kind":"price","title":"错误主体报价","tags":"通用","body":"报价",
                 "source":"测试","date":fixtures.TODAY,"metadata":fixtures.price_meta("A",320,name="乙公司")}
        response=self.call("proc","POST","/api/knowledge",payload)
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json()["code"],"SUPPLIER_IDENTITY_CONFLICT")

    def test_legacy_collisions_keep_registration_and_prices_with_the_right_company(self):
        self.route()
        for name, status, collection in (("甲公司","存续","office-printers"),("乙公司","不存续","office-notebooks")):
            meta=fixtures.supplier_meta(name,"DUP")
            meta["background_snapshot"]={"source_file":"旧资料.md","observed_at":"2000-01-01T09:00:00+08:00",
                "fields":{"registration":{"reference":"REG","excerpt":status,"operating_status":status}}}
            # Reproduce pre-existing records, which were accepted before identity validation.
            with mock.patch.object(Store,"validate_supplier_name"):
                identifier=self.doc("supplier",meta,"档案"+name,collection=collection)
                self.doc("price",fixtures.price_meta("DUP",320,name=name),"报价"+name,collection=collection)
            async def save_legacy_snapshot():
                s=self.client.app.state.store
                row=s.one("SELECT data FROM knowledge WHERE org=? AND id=?","org1",identifier)
                payload=s.read(row["data"])
                payload["metadata"]["background_snapshot"]=meta["background_snapshot"]
                s.execute("UPDATE knowledge SET data=? WHERE org=? AND id=?",s.seal(payload),"org1",identifier)
            self.client.portal.call(save_legacy_snapshot)
        async def refs():
            s=self.client.app.state.store
            return s.knowledge_refs("org1"),s.knowledge_refs("org1","office-notebooks")
        all_refs, scoped_refs=self.client.portal.call(refs)
        for ref in scoped_refs:
            self.assertEqual(ref,next(r for r in all_refs if r["id"]==ref["id"]))
        task=self.submit();self.node()
        report=self.parsed("buyer","GET",f"/api/tasks/{task}/reports/1")
        self.assertEqual({r[2] for r in report["sections"][2]["rows"]},{"甲公司"})
        self.assertEqual({r[2] for r in report["sections"][4]["rows"]},{"甲公司"})
        async def read_groups():
            s=self.client.app.state.store
            c=s.read(s.one("SELECT data FROM reports WHERE task=?",task)["data"])
            return c["nodes"]["1"]["data"]["groups"],c["evidence"]
        groups,evidence=self.client.portal.call(read_groups)
        candidates=groups[0]["candidates"]
        self.assertEqual(len({c["id"] for c in candidates}),2)
        self.assertEqual({c["name"]:c["registration"]["status"] for c in candidates},{"甲公司":"存续","乙公司":"不存续"})
        for identifier,ref in evidence.items():
            if "supplier_id" in ref:
                source=self.parsed("buyer","GET",f"/api/tasks/{task}/reports/1/evidence/{identifier}")
                self.assertEqual(source["metadata"]["entity_id"],ref["supplier_id"])

    def test_registration_selects_latest_snapshot_and_conservative_ties(self):
        def doc(identifier,observed,status):
            return {"id":identifier,"kind":"supplier","visibility":"shared","metadata":{"entity_id":"A","name":"甲公司",
                "background_snapshot":{"observed_at":observed,"fields":{"registration":{"operating_status":status}}}}}
        old=doc("Z-old","2000-01-01T09:00:00+08:00","存续")
        newer=doc("A-new","2001-01-01T09:00:00+08:00","不存续")
        tie=doc("Z-tie","2001-01-01T09:00:00+08:00","存续")
        future=doc("future","2099-01-01T09:00:00+08:00","存续")
        store=mock.Mock();store.doc.side_effect=lambda org,ref:ref
        for refs in ([newer,old,tie,future],[future,tie,old,newer]):
            registrations,_=background_registrations(store,"org1",{"sources":refs,"date":fixtures.TODAY})
            self.assertEqual(registrations["A"]["status"],"不存续")

    def test_old_pending_report_requires_reanalysis_before_approval(self):
        self.route();self.seed();task=self.submit();self.node()
        async def old_report():
            s=self.client.app.state.store
            report=s.read(s.one("SELECT data FROM reports WHERE task=?",task)["data"])
            report["template"]="PRD-2.2/8"
            s.execute("UPDATE reports SET data=? WHERE task=?",s.seal(report),task)
        self.client.portal.call(old_report)
        self.assertTrue(self.dash("buyer")["tasks"][0]["versions"][0]["blocking"])
        response=self.review(task,"approve",{"checked":True})
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json()["code"],"REPORT_RULES_CHANGED")
        self.assertEqual(self.review(task,"rerun",{"from":0,"reason":"采用修正后的规则"}).status_code,200)
        self.node()
        self.assertEqual(self.review(task,"approve",{"version":2,"checked":True}).status_code,200)
        self.assertEqual(self.review(task,"approve",{"version":2,"checked":True},who="finance").status_code,200)

    def test_old_queued_run_restarts_on_retry(self):
        self.route();self.seed();task=self.submit()
        async def old_run():
            s=self.client.app.state.store
            row=s.one("SELECT id,data FROM runs WHERE task=?",task)
            run=s.read(row["data"]);run["template"]="PRD-2.2/8"
            s.execute("UPDATE runs SET data=? WHERE id=?",s.seal(run),row["id"])
        self.client.portal.call(old_run);self.node()
        row=self.dash("buyer")["tasks"][0]
        self.assertEqual(row["error"]["code"],"REPORT_RULES_CHANGED")
        self.assertEqual(self.action(task,"retry").status_code,200)
        self.node()
        self.assertEqual(self.dash("buyer")["tasks"][0]["state"],"pending")

    def multiline_request(self):
        return f"采购 100 把办公椅，{fixtures.SPEC}，另采购 10 台显示器，27 英寸，显示器以台计。"

    def seed_multiline(self):
        self.route();self.seed()
        for entity,amount in (("E",1000),("F",1100),("G",1200)):
            self.doc("supplier",{**fixtures.supplier_meta(entity,entity),"products":"显示器","capability":"27 英寸","availability_unit":"台"},"显示器供应商"+entity)
            self.doc("price",fixtures.price_meta(entity,amount,product="显示器",spec="27 英寸",unit="台",target_unit="台",min_qty=1,max_qty=100),"显示器报价"+entity)

    def test_multiline_without_common_supplier_is_blocked_before_approval(self):
        self.seed_multiline()
        task=self.submit(self.multiline_request());self.node()
        row=self.dash("buyer")["tasks"][0]
        self.assertTrue(row["versions"][0]["blocking"])
        self.assertIn("共同供应商",row["versions"][0]["blockingReason"])
        response=self.review(task,"approve",{"checked":True})
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json()["code"],"SOURCING_GAP")
        report=self.parsed("buyer","GET",f"/api/tasks/{task}/reports/1")
        self.assertIn("拆分申请"," ".join(report["sections"][4]["text"]))
        self.assertEqual(self.review(task,"return",{"reason_code":"invalid_scope","reason":"请拆分申请"}).status_code,200)

    def test_multiline_common_supplier_remains_orderable(self):
        self.seed_multiline()
        for product,spec,unit,amount in (("办公椅",fixtures.SPEC,"把",320),("显示器","27 英寸","台",1000)):
            self.doc("supplier",{**fixtures.supplier_meta("整单公司","ALL"),"products":product,"capability":spec,"availability_unit":unit},"整单公司"+product)
            self.doc("price",fixtures.price_meta("ALL",amount,name="整单公司",product=product,spec=spec,unit=unit,target_unit=unit,min_qty=1,max_qty=200),"整单报价"+product)
        task=self.submit(self.multiline_request());self.node();self.approve(task)
        row=self.dash("proc")["tasks"][0]
        self.assertEqual([c["id"] for c in row["purchase"]["supplier_options"]],["ALL"])
        path=f"/api/tasks/{task}/purchase/progress"
        self.good("proc","POST",path,{"revision":0,"status":"processing","note":"采购办理"})
        self.good("proc","POST",path,{"revision":1,"status":"ordered","note":"整单下单","order":{
            "supplier_id":"ALL","number":"PO-ALL","contract_reference":"QUOTE-ALL","selection_reason":"覆盖全部明细",
            "expected_on":fixtures.FUTURE,"items":[{"line":"1","quantity":100,"unit_price":320},{"line":"2","quantity":10,"unit_price":1000}]}})
        self.assertEqual(self.dash("proc")["tasks"][0]["purchase"]["order"]["total"],42000)

    def markdown_sample(self):
        raw=(Path(__file__).resolve().parents[1]/"examples/笔记本电脑.md").read_text(encoding="utf-8-sig")
        starts=list(re.finditer(r"^## ",raw,re.M))
        return raw[starts[0].start():starts[1].start()]

    def upload(self,raw):
        return self.client.post("/api/knowledge/import-markdown",headers=self.headers["proc"],
            files={"file":("audit.md",raw.encode(),"text/markdown")},data={"category_id":"office-notebooks"})

    def test_reupload_restores_deleted_records_and_keeps_report_evidence(self):
        self.route();raw=self.markdown_sample()
        self.assertEqual(self.upload(raw).status_code,201)
        docs=self.dash("proc")["kb"]
        task=self.submit(fixtures.LAPTOP_REQUEST);self.node()
        for doc in docs:
            self.good("proc","DELETE",f"/api/knowledge/{doc['id']}?rev=1",{"confirmed":True})
        self.client.app.state.core.models.embed_failure=True
        self.assertEqual(self.upload(raw).status_code,503)
        self.assertEqual(self.dash("proc")["kb"],[])
        self.client.app.state.core.models.embed_failure=False
        restored=self.upload(raw)
        self.assertEqual(restored.status_code,201,restored.text)
        self.assertEqual(restored.json()["documents_inserted"],2)
        self.assertEqual({d["rev"] for d in self.dash("proc")["kb"]},{2})
        for doc in docs:
            evidence=self.parsed("buyer","GET",f"/api/tasks/{task}/reports/1/evidence/{doc['id']}")
            self.assertEqual(evidence["rev"],1)
        repeated=self.upload(raw)
        self.assertEqual(repeated.json()["status"],"unchanged")
        self.assertEqual(repeated.json()["documents_inserted"],0)
        self.assertEqual({d["rev"] for d in self.dash("proc")["kb"]},{2})

    def test_reupload_reactivates_archived_records(self):
        raw=self.markdown_sample();self.assertEqual(self.upload(raw).status_code,201)
        for doc in self.dash("proc")["kb"]:
            self.good("proc","POST",f"/api/knowledge/{doc['id']}/state",{"rev":1,"active":False})
        self.assertEqual(self.dash("buyer")["kb"],[])
        restored=self.upload(raw)
        self.assertEqual(restored.json()["documents_inserted"],2)
        self.assertEqual({d["rev"] for d in self.dash("buyer")["kb"]},{3})

    def test_concurrent_import_commits_matching_vectors_or_returns_conflict(self):
        raw=self.markdown_sample()
        async def race():
            class RacingModels(fixtures.FixtureModels):
                def __init__(self):
                    super().__init__();self.arrived=0;self.ready=asyncio.Event()
                async def embed(self,texts):
                    self.arrived+=1;value=self.arrived
                    if value==2:self.ready.set()
                    await self.ready.wait()
                    return [[value,value] for _ in texts],1
            s=self.client.app.state.store;models=RacingModels()
            try:
                results=await asyncio.gather(*(
                    import_markdown(s,models,"org1",filename="audit.md",raw=text,category_id="office-notebooks")
                    for text in (raw,raw.replace("16GB","32GB"))),return_exceptions=True)
                winner=next(i for i,r in enumerate(results) if isinstance(r,dict))
                loser=results[1-winner]
                self.assertIsInstance(loser,Issue)
                self.assertEqual(loser.code,"VERSION_CONFLICT")
                for ref in s.knowledge_refs("org1"):
                    doc=s.doc("org1",ref)
                    expected="16GB" if winner==0 else "32GB"
                    self.assertIn(expected,doc["body"])
                    vector=s.read(s.one("SELECT data FROM vectors WHERE org=? AND id=? AND rev=?","org1",ref["id"],ref["rev"])["data"])
                    self.assertTrue(all(part[2]==[winner+1,winner+1] for part in vector))
            finally:
                await models.close()
        self.client.portal.call(race)


if __name__=="__main__":
    unittest.main()
