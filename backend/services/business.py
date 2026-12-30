import asyncio
import logging
import time
from datetime import datetime
from uuid import uuid4
from weakref import WeakValueDictionary

from backend.services.approvals import ApprovalFlow, PurchaseProgress, REMINDER_INTERVAL, REVIEW_ROLES, STAGES
from backend.infrastructure.database import DATABASE_ERRORS, Issue, digest, now, required
from backend.infrastructure.model_services import ModelIssue
from backend.logging_setup import event, trace
from backend.domain.procurement_rules import specification_questions
from backend.domain.supplier_identity import qualified_supplier_id
from backend.domain.supplier_risk import order_candidates, sourcing_gap
from backend.services.report_output import report_view
from backend.services.workbench import WorkbenchRows
from backend.services.workflow import BUSINESS_TZ, SCHEMA, TEMPLATE, clarification_reference, emit, execute_stage, new_run

log = logging.getLogger("procurement.worker")
REASONS = {"insufficient_evidence":"证据不足", "invalid_scope":"需求口径需修订", "blocking_risk":"阻断风险", "other":"其他"}
AUTO_APPROVAL_NOTE = "当前阶段超过 48 小时未审批，系统自动通过。"


class Procurement:
    def __init__(self, store, models):
        self.store, self.models = store, models
        self.approvals, self.purchases = ApprovalFlow(store), PurchaseProgress(store)
        self.reference_locks = WeakValueDictionary()
        self.worker_heartbeats = {}

    def access(self, user, roles):
        if user["role"] not in roles:
            raise Issue(403,"当前账号无权执行此操作。","FORBIDDEN")

    def task(self, user, task_id, *, include_deleted=False):
        row = self.store.one("SELECT * FROM tasks WHERE id=? AND org=? AND (state!='deleted' OR ?)",
                             task_id,user["org"],include_deleted)
        if not row:
            raise Issue(404,"找不到采购任务。","NOT_FOUND")
        return row

    def owner_task(self, user, task_id, *, include_deleted=False):
        self.access(user, ("requester",))
        row = self.task(user,task_id,include_deleted=include_deleted)
        if row["owner"] != user["id"]:
            raise Issue(404,"找不到采购任务。","NOT_FOUND")
        return row

    def submit(self, user, raw, idem, collection=None):
        started = time.perf_counter()
        self.access(user, ("requester",))
        raw, idem = required(raw, "采购需求"), required(idem, "幂等键", 100)
        collection = collection.strip() if collection else None
        fingerprint = digest(repr((raw, collection))) if collection else digest(raw)
        store = self.store
        with store.transaction():
            row = store.one("SELECT id,digest,state FROM tasks WHERE org=? AND owner=? AND idem=?", user["org"], user["id"], idem)
            if row:
                if row["digest"] != fingerprint:
                    raise Issue(409,"相同提交键对应的采购需求已变化。","IDEMPOTENCY_CONFLICT")
                return {"id":row["id"], "state":row["state"], "reused":True}
            category = None
            if collection:
                category = next((item for item in store.knowledge_categories(user["org"]) if item["id"] == collection),None)
                docs = (store.doc(user["org"],ref) for ref in store.knowledge_refs(user["org"],collection)) if category else ()
                if not any(doc["visibility"]=="shared" and doc["collection"]==collection for doc in docs):
                    raise Issue(400,"所选分类中没有可检索的共享资料。请选择其他需求分类。","CATEGORY_UNAVAILABLE")
            latest = store.one("""SELECT coalesce(t.display_number,t.seq) AS number,
                EXISTS (SELECT 1 FROM tasks a WHERE a.org=t.org AND a.owner=t.owner AND a.state!='deleted') AS has_active
                FROM tasks t WHERE t.org=? AND t.owner=? ORDER BY t.seq DESC LIMIT 1""",user["org"],user["id"])
            display_number = latest["number"]+1 if latest and latest["has_active"] else 1
            row = store.execute("INSERT INTO tasks(org,owner,idem,digest,input,state,run,updated,display_number) VALUES(?,?,?,?,?,?,?,?,?)",
                           user["org"],user["id"],idem,fingerprint,store.seal(raw),"running","",now(),display_number)
            task_id = f"PR-{row.lastrowid:06}"
            store.execute("UPDATE tasks SET id=? WHERE seq=?", task_id,row.lastrowid)
            run = new_run(store, task_id, user["org"], raw, self.models.model, category=category)
            store.execute("UPDATE tasks SET run=? WHERE id=?",run,task_id)
            store.audit(user,"task.submitted",task_id,{"run":run,"accepted_ms":round((time.perf_counter()-started)*1000,2)})
        return {"id":task_id,"state":"running","reused":False}

    def active_run(self, task):
        row = self.store.one("SELECT * FROM runs WHERE id=?",task["run"])
        return row, self.store.read(row["data"])

    async def clarification_reference(self,user,task_id,revision):
        store = self.store
        self.owner_task(user,task_id)
        lock = self.reference_locks.setdefault(task_id,asyncio.Lock())
        async with lock:
            task = self.owner_task(user,task_id)
            row,run = self.active_run(task)
            if task["state"]!="clarify" or row["updated"]!=revision:
                raise Issue(409,"需求已变化，请刷新当前补充说明。","STATE_CONFLICT")
            category = run.get("category")
            refs = store.knowledge_refs(task["org"],category["id"] if category else None)
            key = digest(repr(("clarification-reference-v4",self.models.model,run["input"],refs)))
            cached = run.get("clarification_reference")
            if cached and cached["key"]==key:
                return cached["data"]
            draft = await clarification_reference(store,self.models,task["org"],run["input"],run["nodes"]["0"]["data"],refs)
            with store.transaction():
                latest = self.owner_task(user,task_id)
                active,payload = self.active_run(latest)
                if latest["state"]!="clarify" or active["id"]!=row["id"] or active["updated"]!=revision:
                    raise Issue(409,"需求已变化，请刷新当前补充说明。","STATE_CONFLICT")
                if draft["model_status"]=="ready" and draft["source_status"]!="unavailable":
                    payload["clarification_reference"] = {"key":key,"data":draft}
                    store.execute("UPDATE runs SET data=? WHERE id=?",store.seal(payload),active["id"])
            return draft

    def sync_run(self, row, state, run, *, step=None):
        self.store.execute("UPDATE runs SET state=?,step=?,data=?,updated=?,lease=NULL,expires=NULL WHERE id=?",
                           state,row["step"] if step is None else step,self.store.seal(run),now(),row["id"])
        self.store.execute("UPDATE tasks SET state=?,updated=? WHERE id=?",state,now(),row["task"])

    def task_action(self, user, task_id, action, body):
        if action == "delete":
            self.delete_tasks(user,[task_id],body.get("confirmed"))
            return {"id":task_id}
        store = self.store
        with store.transaction():
            task = self.owner_task(user, task_id)
            row, run = self.active_run(task)
            state = task["state"]
            if action == "cancel" and state in ("running","clarify"):
                self.sync_run(row,"canceled",run)
            elif action == "withdraw" and state == "pending":
                self.close_pending_review(user,task,body.get("version"),"withdrawn","申请人撤回。")
                self.sync_run(row,"withdrawn",run)
            elif action == "supplement" and state == "clarify":
                new_text = required(body.get("raw"),"补充说明")
                combined = required(run["input"] + "\n申请人补充：" + new_text,"需求及补充内容",12000)
                run.setdefault("clarifications",[]).append({"prior":run["nodes"].get("0"),"provided_at":now()})
                run["input"] = combined
                run["clarification_seconds"] += max(0, int((datetime.fromisoformat(now()) - datetime.fromisoformat(row["updated"])).total_seconds()))
                store.execute("UPDATE tasks SET input=? WHERE id=?",store.seal(combined),task_id)
                self.sync_run(row,"running",run,step=0)
            elif action == "retry" and state == "failed":
                if run["configured_model"] != self.models.model or run.get("template") != TEMPLATE or run["errors"][-1]["code"] == "CHAT_MODEL_CHANGED":
                    start = new_run(store, task_id, user["org"], run["input"], self.models.model, category=run.get("category"))
                    store.execute("UPDATE tasks SET state='running',run=?,updated=? WHERE id=?",start,now(),task_id)
                else:
                    run["retry_count"] += 1
                    self.sync_run(row,"running",run)
            elif action == "resubmit" and state in ("returned","withdrawn"):
                raw = required(body.get("raw"),"修订后的采购需求",12000)
                start = new_run(store,task_id,user["org"],raw,self.models.model,category=run.get("category"))
                store.execute("UPDATE tasks SET run=?,input=?,state='running',updated=? WHERE id=?",start,store.seal(raw),now(),task_id)
            else:
                raise Issue(409,"任务状态已变化，请刷新后再操作。","STATE_CONFLICT")
            store.audit(user,"task."+action,task_id,{"previous":state})
        return {"id":task_id}

    def delete_tasks(self, user, identifiers, confirmed):
        if confirmed is not True:
            raise Issue(422,"请勾选确认后再删除采购申请。","CONFIRMATION_REQUIRED")
        if not isinstance(identifiers,list) or not identifiers or any(not isinstance(task_id,str) or not task_id for task_id in identifiers):
            raise Issue(422,"请选择要删除的采购申请。","INVALID_INPUT")
        removed = 0
        with self.store.transaction():
            tasks = [self.owner_task(user,task_id,include_deleted=True) for task_id in dict.fromkeys(identifiers)]
            for task in tasks:
                if task["state"]!="deleted":
                    self.delete_task(user,task)
                    removed += 1
        return {"removed":removed}

    def delete_task(self, user, task):
        store, task_id = self.store, task["id"]
        state = task["state"]
        if store.one("SELECT 1 FROM reports WHERE task=?",task_id):
            row, run = self.active_run(task)
            if state=="pending":
                current = store.one("SELECT version FROM reviews WHERE task=? AND state='pending'",task_id)
                self.close_pending_review(user,task,current["version"] if current else None,"void","申请人删除。",kind="task_deleted")
            elif state=="approved":
                report = store.one("SELECT version,data FROM reports WHERE task=? AND run=? AND state='approved'",task_id,row["id"])
                if report:
                    name = self.name(store.read(report["data"]))
                    for member in self.purchases.team(task["org"]):
                        emit(store,task["org"],member["id"],"task_deleted",task_id,report["version"],name)
            self.sync_run(row,"deleted",run)
        else:
            store.execute("DELETE FROM outbox WHERE org=? AND id LIKE ?",user["org"],task_id+":%")
            store.execute("DELETE FROM inbox WHERE org=? AND recipient=? AND id LIKE ?",user["org"],user["id"],task_id+":%")
            store.execute("DELETE FROM runs WHERE task=?",task_id)
            store.execute("UPDATE tasks SET input=?,run='',state='deleted',updated=? WHERE id=?",store.seal(""),now(),task_id)
        store.audit(user,"task.delete",task_id,{"previous":state})

    def current_review(self, task, expected):
        store = self.store
        if task["state"] != "pending" or type(expected) is not int:
            raise Issue(409,"须操作当前待复核版本。","VERSION_CONFLICT")
        review = store.one("SELECT * FROM reviews WHERE task=? AND state='pending'",task["id"])
        if not review or expected != review["version"]:
            raise Issue(409,"当前复核版本已变化，请刷新。","VERSION_CONFLICT")
        report = store.one("SELECT * FROM reports WHERE task=? AND version=? AND run=?",task["id"],expected,task["run"])
        if not report or report["state"] != "pending":
            raise Issue(409,"当前复核版本已关闭。","VERSION_CONFLICT")
        return report, review, store.read(report["data"]), store.read(review["data"])

    @staticmethod
    def name(content):
        lines = content["nodes"]["0"]["data"]["lines"]
        return lines[0]["name"] + (f"等 {len(lines)} 项" if len(lines)>1 else "")

    def close_version(self, task, report, review, details, user, state, reason):
        details.update(decision=state,reason=reason,actor=user["id"] if user else None,
                       reviewer_name=user["name"] if user else "系统自动审批",decided_at=now())
        store = self.store
        store.execute("UPDATE reviews SET state=?,data=? WHERE id=?",state,store.seal(details),review["id"])
        store.execute("UPDATE reports SET state=? WHERE task=? AND version=?",state,task["id"],report["version"])

    def close_pending_review(self, user, task, version, state, reason, *, kind=None):
        report, review, content, details = self.current_review(task,version)
        stage = self.approvals.current(task["id"],version)
        self.close_version(task,report,review,details,user,state,reason)
        self.approvals.close(user,task["id"],version,state,reason)
        emit(self.store,task["org"],stage["assignee"] if stage else review["assignee"],kind or state,task["id"],version,self.name(content))

    def approve_review(self, user, task, stage, review_record, note):
        report, review, content, details = review_record
        task_id, version = task["id"], report["version"]
        if content.get("template") != TEMPLATE:
            raise Issue(409,"报告分析规则已更新，请从需求概况重新分析后再审批。","REPORT_RULES_CHANGED")
        risks = content["nodes"]["3"]["data"]["items"]
        if any(r["blocking"] and r["id"] not in details["clearances"] for r in risks):
            raise Issue(409,"仍有未处置的阻断项，当前版本无法通过。","BLOCKING_RISK")
        if gap := sourcing_gap(content["nodes"]["4"]["data"]):
            raise Issue(409,gap,"SOURCING_GAP")

        name = self.name(content)
        if stage and not self.approvals.approve(user,task,version,stage,name,note):
            return {"id":task_id,"state":"pending"}
        row, run = self.active_run(task)
        self.close_version(task,report,review,details,user,"approved",note)
        details["approval_steps"] = self.approvals.public_steps(task_id,version)
        approved = {**report,"state":"approved"}
        content["locked_views"] = {
            "shared":report_view(approved,content,details,user or {"role":"requester"}),
            "manager":report_view(approved,content,details,{"role":"manager"}),
        }
        store = self.store
        store.execute("UPDATE reports SET data=? WHERE task=? AND version=?",store.seal(content),task_id,version)
        self.sync_run(row,"approved",run)
        self.purchases.start(task,version,name,two_level=bool(stage))
        if not stage:
            emit(store,task["org"],task["owner"],"approved",task_id,version,name)
        store.audit(user,"review.approve",task_id,{"version":version,"review":review["id"],"automatic":user is None},org=task["org"])
        return {"id":task_id,"state":"approved"}

    def review_action(self, user, task_id, action, body):
        self.access(user,REVIEW_ROLES)
        store = self.store
        with store.transaction():
            task = self.task(user,task_id)
            if task["owner"] == user["id"] or not self._versions(user,task):
                raise Issue(403,"当前任务未授权给该账号。","FORBIDDEN")
            review_record = self.current_review(task,body.get("version"))
            report, review, content, details = review_record
            stage = self.approvals.current(task_id,report["version"])
            assignee = stage["assignee"] if stage else review["assignee"]
            if stage and stage["stage"]!=body.get("stage") and user["role"]==body.get("stage"):
                raise Issue(409,"当前审批阶段已变化。","STATE_CONFLICT")
            if task["owner"] == user["id"] or assignee != user["id"] or (
                (stage and user["role"]!=stage["stage"]) or (not stage and user["role"]!="reviewer")
            ):
                raise Issue(403,"当前待办未分配给该账号。","FORBIDDEN")
            if stage and stage["stage"]!=body.get("stage"):
                raise Issue(409,"请选择当前审批阶段。","STATE_CONFLICT")
            reason = body.get("reason","")
            if action == "approve":
                if body.get("checked") is not True:
                    raise Issue(400,"请确认已核查可用证据及已披露缺口。")
                note = required(reason,"审批意见",800) if reason else ""
                return self.approve_review(user,task,stage,review_record,note)
            row, run = self.active_run(task)
            if action == "return":
                reason_code = body.get("reason_code")
                if reason_code not in REASONS:
                    raise Issue(400,"请选择退回原因。")
                reason = REASONS[reason_code] + "：" + required(reason,"补充要求",800)
                self.close_version(task,report,review,details,user,"returned",reason)
                self.approvals.close(user,task_id,report["version"],"returned",reason)
                self.sync_run(row,"returned",run)
                emit(store,task["org"],task["owner"],"returned",task_id,report["version"],self.name(content),reason)
            elif action == "rerun":
                start = body.get("from")
                if type(start) is not int or not 0 <= start <= 4:
                    raise Issue(400,"请选择有效的重分析起点。")
                if start and run["configured_model"] != self.models.model:
                    raise Issue(409,"模型版本已调整，请从需求分析开始重跑。")
                reason = required(reason,"重分析原因",800)
                self.close_version(task,report,review,details,user,"void",reason)
                self.approvals.close(user,task_id,report["version"],"void",reason)
                store.execute("UPDATE runs SET state='void',updated=? WHERE id=?",now(),row["id"])
                new_id = new_run(store,task_id,task["org"],run["input"],self.models.model,previous=run,start=start)
                store.execute("UPDATE tasks SET run=?,state='running',updated=? WHERE id=?",new_id,now(),task_id)
                emit(store,task["org"],task["owner"],"rerun",task_id,report["version"],self.name(content),reason)
            elif action == "clear":
                risk = next((r for r in content["nodes"]["3"]["data"]["items"] if r["id"] == body.get("risk")),None)
                if not risk or not risk["blocking"] or not risk["clearance"] or risk["id"] in details["clearances"]:
                    raise Issue(409,"该风险没有适用的解除规则或已处置。")
                evidence_id = required(body.get("evidence"),"补证资料编号",80)
                latest = next((doc for doc in store.docs(user["org"],True) if doc["id"] == evidence_id),None)
                doc = latest and store.doc(user["org"],latest)
                date = datetime.now(BUSINESS_TZ).date().isoformat()
                if not doc or doc["kind"]!="supplier" or doc["visibility"]!="shared":
                    raise Issue(400,"请输入当前有效且可共享的供应商资料编号。")
                m = doc["metadata"]
                valid = ((risk["type"] == "invalid_qualification" and m["qualification"] == "valid" and
                          m["qualification_until"] and m["qualification_until"] >= date) or
                         (risk["type"] == "inactive_supplier" and m["operation"] == "active"))
                identities = {m["entity_id"], qualified_supplier_id(m["entity_id"],m["name"])}
                if not valid or m["registry"] != "verified" or risk["entity"] not in identities or doc["date"] < content["date"] or doc["date"] > date:
                    raise Issue(400,"补证须匹配同一主体、覆盖阻断条件，且有当前有效的已核验记录。")
                details["clearances"][risk["id"]] = {"id":doc["id"],"rev":doc["rev"],"reason":required(reason,"解除依据",800),
                    "actor":user["id"],"at":now(),"title":doc["title"],"source":doc["source"],"date":doc["date"]}
                store.execute("UPDATE reviews SET data=? WHERE id=?",store.seal(details),review["id"])
            else:
                raise Issue(404,"未知复核操作。")
            store.audit(user,"review."+action,task_id,{"version":report["version"],"review":review["id"]})
        return {"id":task_id,"state":None}

    def remind(self,user,task_id,body):
        self.access(user,("requester",))
        reason = body.get("reason")
        reason = required(reason,"催审原因",800) if reason not in (None,"") else ""
        with self.store.transaction():
            task = self.owner_task(user,task_id)
            report,_,content,_ = self.current_review(task,body.get("version"))
            self.approvals.remind(user,task,report["version"],body.get("stage"),self.name(content),reason)
        return {"ok":True}

    def purchase_action(self,user,task_id,action,body):
        self.access(user,("requester","procurement"))
        with self.store.transaction():
            task = self.owner_task(user,task_id) if user["role"]=="requester" else self.task(user,task_id)
            if task["state"]!="approved":
                raise Issue(409,"两级审批通过后才能办理或追问采购。")
            approved = self.store.one("SELECT * FROM reports WHERE task=? AND state='approved' ORDER BY version DESC LIMIT 1",task_id)
            if not approved:
                raise Issue(409,"找不到当前通过的审批报告。")
            event = self.purchases.update(user,task,approved["version"],self.name(self.store.read(approved["data"])),action,body)
        return {"event":event}

    def assign(self,user,task_id,version,account):
        self.access(user,("admin",))
        store = self.store
        with store.transaction():
            task = self.task(user,task_id)
            report,review,content,_ = self.current_review(task,version)
            if self.approvals.current(task_id,version):
                raise Issue(409,"请在审批规则中配置直属领导或财务审批人。")
            self.reviewer(user["org"], account, task["owner"])
            if review["assignee"]:
                raise Issue(409,"该待办已指派。")
            store.execute("UPDATE reviews SET assignee=? WHERE id=?",account,review["id"])
            emit(store,task["org"],account,"pending",task_id,report["version"],self.name(content))
            store.audit(user,"review.assigned",task_id,{"review":review["id"],"assignee":account})

    def reviewer(self,org,account,owner=None):
        if account == owner or not self.store.one("SELECT 1 FROM accounts WHERE org=? AND id=? AND role='reviewer' AND active=1",org,account):
            raise Issue(400,"所选账号须是同一组织的有效复核人，且不能是申请人。")

    def routing(self,user,category,account):
        self.access(user,("admin",))
        category = required(category,"品类",70)
        store = self.store
        with store.transaction():
            if account:
                self.reviewer(user["org"],account)
                store.execute("INSERT INTO routing VALUES(?,?,?) ON CONFLICT(org,category) DO UPDATE SET reviewer=excluded.reviewer",
                              user["org"],category,account)
            else:
                store.execute("DELETE FROM routing WHERE org=? AND category=?",user["org"],category)
            store.audit(user,"routing.updated",category,{"reviewer":account})

    def finish(self, row, task, run):
        store = self.store
        version = store.one("SELECT coalesce(max(version),0)+1 AS n FROM reports WHERE task=?",task["id"])["n"]
        run["review_ready"] = now()
        content = {**run, "run_id":row["id"]}
        store.execute("INSERT INTO reports VALUES(?,?,?,?,?)",task["id"],version,row["id"],"pending",store.seal(content))
        review_id = uuid4().hex
        store.execute("INSERT INTO reviews(id,task,version,assignee,state,data) VALUES(?,?,?,?,?,?)",review_id,task["id"],version,None,"pending",
                      store.seal({"clearances":{},"created":now(),"reason":"","actor":None}))
        self.sync_run(row,"pending",run,step=5)
        self.approvals.create(task,version,self.name(content))
        store.audit(None,"review.created",task["id"],{"version":version,"run":row["id"],"review":review_id},org=task["org"])

    async def worker(self, stop):
        worker_id = id(asyncio.current_task())
        while not stop.is_set():
            self.worker_heartbeats[worker_id] = time.time()
            try:
                try:
                    self.store.outbox()
                except DATABASE_ERRORS:
                    log.warning("站内信投递暂缓，待办可继续处理。")
                worked = await self.run_once()
                if worked:
                    continue
            except Exception:
                log.exception("后台工作器本轮失败，将继续检查。")
            try:
                await asyncio.wait_for(stop.wait(), .65)
            except TimeoutError:
                pass

    async def approval_worker(self, stop):
        while not stop.is_set():
            try:
                self.approve_expired_steps()
            except Exception:
                log.exception("超时审批检查失败，稍后重试。")
            try:
                await asyncio.wait_for(stop.wait(),5)
            except TimeoutError:
                pass

    def approve_expired_steps(self):
        store = self.store
        epoch = int(time.time())
        expired = store.many("""SELECT s.task,s.version,s.stage FROM approval_steps s
            JOIN tasks t ON t.id=s.task JOIN reports r ON r.task=s.task AND r.version=s.version AND r.run=t.run
            WHERE s.state='pending' AND s.deadline_at<=? AND t.state='pending' AND r.state='pending'
            ORDER BY s.deadline_at,s.task""",epoch)
        for candidate in expired:
            try:
                with store.transaction():
                    task = store.one("SELECT * FROM tasks WHERE id=? AND state='pending'",candidate["task"])
                    if not task:
                        continue
                    stage = self.approvals.current(task["id"],candidate["version"])
                    if not stage or stage["stage"]!=candidate["stage"] or stage["deadline_at"] is None or stage["deadline_at"]>epoch:
                        continue
                    review_record = self.current_review(task,candidate["version"])
                    self.approve_review(None,task,stage,review_record,AUTO_APPROVAL_NOTE)
            except Issue as error:
                if error.code not in ("VERSION_CONFLICT","BLOCKING_RISK","SOURCING_GAP","REPORT_RULES_CHANGED"):
                    raise

    async def run_once(self):
        """Claim one run and execute its next node; returns False when the queue is empty."""
        while True:
            store = self.store
            epoch = int(time.time())
            lease = uuid4().hex
            with store.transaction():
                row = store.one("""SELECT r.* FROM runs r JOIN tasks t ON t.run=r.id
                    WHERE r.state='running' AND t.state='running' AND (r.expires IS NULL OR r.expires<?)
                    ORDER BY r.updated LIMIT 1""",epoch)
                if not row:
                    return False
                store.execute("UPDATE runs SET lease=?,expires=? WHERE id=?",lease,epoch+150,row["id"])
                task = store.one("SELECT * FROM tasks WHERE id=?",row["task"])
                run = store.read(row["data"])
            with trace(row["id"]):
                event(log, "agent.node_claimed", run=row["id"], task=row["task"], org=task["org"], stage=row["step"])
                if await self.execute_node(row, task, run, lease):
                    return True

    async def execute_node(self, row, task, run, lease):
        store = self.store
        worker_id = id(asyncio.current_task())
        step = row["step"]
        started = time.monotonic()
        node = failure = None

        async def heartbeat():
            while True:
                await asyncio.sleep(15)
                self.worker_heartbeats[worker_id] = time.time()
                if not store.execute("UPDATE runs SET expires=? WHERE id=? AND lease=? AND state='running'",
                                     int(time.time())+150,row["id"],lease).rowcount:
                    operation.cancel()
                    return

        async def run_node():
            if run.get("template") != TEMPLATE:
                raise ModelIssue("REPORT_RULES_CHANGED","分析规则已更新，请重试以按新规则从需求概况重新运行。")
            if run["configured_model"] != self.models.model and step < 5:
                raise ModelIssue("MODEL_CONFIGURATION_CHANGED","模型配置已变化。重试后会从需求分析启动新运行。")
            return await execute_stage(self.models,store,task["org"],run,step) if step < 5 else None

        operation = asyncio.create_task(self.traced(row["id"], run_node))
        renew = asyncio.create_task(heartbeat())
        try:
            node = await operation
        except ModelIssue as error:
            log.warning("节点失败 run=%s task=%s stage=%s code=%s attempts=%s retryable=%s",
                        row["id"], row["task"], step, error.code, error.attempts, error.retryable)
            failure = {"code":error.code,"message":str(error),"retryable":error.retryable,"attempts":error.attempts}
        except asyncio.CancelledError:
            current_task = asyncio.current_task()
            if current_task is not None and not current_task.cancelling():
                return False
            store.execute("UPDATE runs SET lease=NULL,expires=NULL WHERE id=? AND lease=?",row["id"],lease)
            raise
        except Exception:
            log.exception("节点执行失败，run=%s stage=%s",row["id"],step)
            failure = {"code":"NODE_INTERNAL","message":"节点执行出错，可从当前节点重试。","attempts":1,"retryable":True}
        finally:
            renew.cancel()
            await asyncio.gather(renew,return_exceptions=True)
            if not operation.done():
                operation.cancel()
                await asyncio.gather(operation,return_exceptions=True)
        try:
            with store.transaction():
                current = store.one("SELECT lease,state FROM runs WHERE id=?",row["id"])
                active = store.one("SELECT run,state FROM tasks WHERE id=?",row["task"])
                if current != {"lease":lease,"state":"running"} or active != {"run":row["id"],"state":"running"}:
                    event(log, "agent.node_abandoned", logging.WARNING, run=row["id"], task=row["task"],
                          stage=step, reason="lease_or_task_state_changed")
                    return False
                if failure:
                    failure.update(at=now(),step=step,elapsed_ms=round((time.monotonic()-started)*1000),schema_version=SCHEMA)
                    run["errors"].append(failure)
                    self.sync_run(row,"failed",run)
                    store.audit(None,"node.failed",row["task"],{"run":row["id"],"step":step,"code":failure["code"]},org=task["org"])
                    log.error("运行失败 run=%s task=%s stage=%s code=%s elapsed_ms=%s",
                              row["id"], row["task"], step, failure["code"], failure["elapsed_ms"])
                    event(log, "agent.node_failed", logging.ERROR, run=row["id"], task=row["task"], org=task["org"],
                          stage=step, code=failure["code"], retryable=failure["retryable"],
                          attempts=failure["attempts"], elapsed_ms=failure["elapsed_ms"])
                elif step == 5:
                    log.info("送审完成 run=%s task=%s elapsed_ms=%s", row["id"], row["task"],
                             round((time.monotonic()-started)*1000))
                    event(log, "agent.review_submitted", run=row["id"], task=row["task"], org=task["org"],
                          elapsed_ms=round((time.monotonic()-started)*1000))
                    self.finish(row,task,run)
                else:
                    run["nodes"][str(step)] = node
                    status = node["status"]
                    log.info("节点完成 run=%s task=%s stage=%s status=%s elapsed_ms=%s",
                             row["id"], row["task"], step, status, round((time.monotonic()-started)*1000))
                    event(log, "agent.node_finished",
                          logging.WARNING if status == "degraded" else logging.INFO,
                          run=row["id"], task=row["task"], org=task["org"], stage=step, status=status,
                          retrieval=len(node["retrieval"]), warnings=node["warnings"],
                          elapsed_ms=round((time.monotonic()-started)*1000))
                    if node["workflow"]["state"] == "clarify":
                        self.sync_run(row,"clarify",run)
                        occurrence = uuid4().hex
                        questions = specification_questions(node["data"]["lines"])
                        emit(store,task["org"],task["owner"],"clarify",row["task"],0,
                             note="\n".join(questions + node["missing_fields"]),event=occurrence)
                    else:
                        self.sync_run(row,"running",run,step=node["workflow"]["next_step"])
                    store.audit(None,"node."+status,row["task"],{"run":row["id"],"step":step},org=task["org"])
        except DATABASE_ERRORS:
            if step != 5:
                raise
            with store.transaction():
                if store.one("SELECT 1 FROM runs WHERE id=? AND lease=? AND state='running'",row["id"],lease):
                    run["errors"].append({"code":"REVIEW_PERSIST","message":"送审持久化失败。重试将直接恢复送审。","step":5,
                                          "attempts":1,"retryable":True,"at":now(),"schema_version":SCHEMA})
                    self.sync_run(row,"failed",run)
        return True

    @staticmethod
    async def traced(run_id, operation):
        """Bind the run id so every agent and retrieval line of this node shares one trace."""
        with trace(run_id):
            return await operation()

    def _versions(self,user,task, *, rows=None, steps=None):
        if rows is None:
            rows = self.store.many("""SELECT p.*,r.assignee,r.id AS review_id,r.data AS review_data FROM reports p
                                  JOIN reviews r ON p.task=r.task AND p.version=r.version WHERE p.task=? ORDER BY p.version""",task["id"])
        if user["role"] == "reviewer":
            return [r for r in rows if r["assignee"]==user["id"] and task["owner"]!=user["id"]]
        if user["role"] in STAGES:
            if steps is None:
                steps = self.store.many("SELECT * FROM approval_steps WHERE task=?",task["id"])
            allowed = {step["version"] for step in steps if step["stage"]==user["role"]
                       and user["id"] in (step["assignee"],step["actor"]) and step["state"] not in ('waiting','skipped')}
            return [r for r in rows if r["version"] in allowed]
        if user["role"] in ("manager","procurement"):
            return [r for r in rows if r["state"]=="approved"]
        return rows if user["role"]=="requester" and task["owner"]==user["id"] else []

    def report(self,user,task_id,version):
        task = self.task(user,task_id,include_deleted=True)
        entry = next((r for r in self._versions(user,task) if r["version"]==version),None)
        if not entry:
            raise Issue(404,"找不到当前账号可访问的报告版本。","NOT_FOUND")
        review = self.store.read(entry["review_data"])
        review["approval_steps"] = self.approvals.public_steps(task_id,version)
        active = self.approvals.current(task_id,version)
        review["can_clear"] = (active["assignee"]==user["id"] and active["stage"]==user["role"]) if active else (
            entry["assignee"]==user["id"] and user["role"]=="reviewer")
        return entry, self.store.read(entry["data"]), review

    def remove_personal_record(self, user, kind, record_id, *, version=None):
        store = self.store
        with store.transaction():
            if kind == "history":
                task = self.task(user,record_id,include_deleted=True)
                if not any(report["version"]==version for report in self._versions(user,task)):
                    raise Issue(404,"找不到当前账号可访问的历史版本。","NOT_FOUND")
                removal_id = f"{record_id}:{version}"
            else:
                if not store.one("SELECT 1 FROM inbox WHERE id=? AND recipient=? AND org=?",record_id,user["id"],user["org"]):
                    raise Issue(404,"找不到消息。","NOT_FOUND")
                removal_id = record_id
            updated = store.execute("INSERT OR IGNORE INTO personal_removals VALUES(?,?,?,?,?)",
                                    user["org"],user["id"],kind,removal_id,now())
            if updated.rowcount:
                store.audit(user,kind+".removed",record_id,{"version":version} if version is not None else None)

    def remove_read_messages(self, user, identifiers=None):
        store = self.store
        with store.transaction():
            messages = {row['id']:row for row in store.many(
                "SELECT id,read_at FROM inbox WHERE org=? AND recipient=?",user['org'],user['id'])}
            selected = set(identifiers) if identifiers is not None else {key for key,row in messages.items() if row['read_at']}
            if selected - messages.keys():
                raise Issue(404,"找不到当前账号的消息。","NOT_FOUND")
            if any(not messages[key]['read_at'] for key in selected):
                raise Issue(409,"只能批量删除已读消息，请刷新后重试。","STATE_CONFLICT")
            count = 0
            for identifier in sorted(selected):
                updated = store.execute("INSERT OR IGNORE INTO personal_removals VALUES(?,?,?,?,?)",
                                        user['org'],user['id'],'inbox',identifier,now())
                if updated.rowcount:
                    count += 1
                    store.audit(user,'inbox.removed',identifier)
            return {'removed':count,'ids':sorted(selected)}

    def evidence(self,user,task_id,version,evidence_id):
        if user["role"] not in ("requester","procurement",*REVIEW_ROLES):
            raise Issue(403,"当前角色无权查看证据原文。","FORBIDDEN")
        _, content, review = self.report(user,task_id,version)
        ref = content["evidence"].get(evidence_id) or next(
            (c for c in review["clearances"].values() if f"{c['id']}@{c['rev']}" == evidence_id),None)
        doc = ref and self.store.doc(user["org"],ref)
        if not doc or doc["visibility"] != "shared":
            raise Issue(404,"找不到可访问的证据。","NOT_FOUND")
        return {**doc,"retrieved":ref.get("retrieved",ref.get("at")),"offset":ref.get("offset",0),"excerpt":ref.get("excerpt","")}

    def task_data(self,user,task, *, loaded=None):
        allowed = self._versions(user,task,rows=loaded.reports[task["id"]],steps=loaded.approvals[task["id"]]) if loaded is not None else self._versions(user,task)
        own = user["role"] == "requester" and task["owner"]==user["id"]
        is_proc = user["role"]=="procurement"
        if not own and not allowed and not (is_proc and task["state"]=="pending"):
            return None
        ongoing = (loaded.pending.get(task["id"]) if loaded is not None else
                   self.store.one("SELECT version FROM reviews WHERE task=? AND state='pending'",task["id"])) if task["state"]=="pending" else None
        if ongoing and not (own or is_proc or any(r["version"]==ongoing["version"] for r in allowed)):
            ongoing = None
        current = self.approvals.current(task["id"],ongoing["version"],steps=loaded.steps(task["id"],ongoing["version"]) if loaded is not None else None) if ongoing else None
        can_review = bool(current and current["assignee"]==user["id"] and current["stage"]==user["role"])
        if not current and user["role"]=="reviewer":
            can_review = bool(allowed and allowed[-1]["state"]=="pending" and ongoing)
        versions, decoded_reports = [], {}
        for r in allowed:
            report = self.store.read(r["data"])
            decoded_reports[r["version"]] = report
            review = self.store.read(r["review_data"])
            risk_report = report["nodes"]["3"]["data"]
            risks = risk_report["items"]
            prices = report["nodes"]["2"]["data"]
            summary = report["nodes"]["4"]["data"]
            gap = sourcing_gap(summary)
            if r["state"]=="pending" and report.get("template")!=TEMPLATE:
                gap = "报告分析规则已更新，请重新分析后再审批。"
            versions.append({"n":r["version"],"state":r["state"],"when":review["created"],"input":self.input_view(report),
                             "reason":review["reason"],"decisionAt":review.get("decided_at"),"assignee":r["assignee"],
                             "actor":review.get("reviewer_name"),
                             "blocking":bool(gap) or any(x["blocking"] and x["id"] not in review["clearances"] for x in risks),
                             "blockingReason":gap,
                             "priority":not prices["complete"] or any(x["level"]=="高" or x["type"] in ("single_source","source_limit","source_conflict") for x in risks)
                             or any(row["level"]=="重点复核" for row in risk_report.get("assessments",[]))
                             or any(report["nodes"][str(step)]["data"].get("agent_review",{}).get("status") in ("limited","incomplete") for step in range(5))})
        if own or (is_proc and not allowed):
            if loaded is None:
                row,run = self.active_run(task)
            else:
                row = loaded.runs[task["run"]]
                run = self.store.read(row["data"])
            state,step = task["state"],row["step"]
        else:
            r = allowed[-1]
            run = decoded_reports[r["version"]]
            state = r["state"] if r["state"]!="void" else "running"
            if task["state"] in ("canceled","deleted"):
                state = task["state"]
            step = 5
        input_view = self.input_view(run)
        if user["role"] == "manager" or (is_proc and not allowed):
            input_view["raw"] = ""
            if is_proc:
                input_view.update(lines=[],missing=[],budget=None)
            for version in versions:
                version["input"]["raw"] = ""
        approval_version = ongoing["version"] if ongoing else (versions[-1]["n"] if versions else None)
        steps = self.approvals.public_steps(task["id"],approval_version,steps=loaded.steps(task["id"],approval_version) if loaded is not None else None) if approval_version else []
        can_remind = bool(current and current["assignee"] and own)
        if can_remind and current["reminded_at"]:
            can_remind = int(time.time())-current["reminded_at"]>=REMINDER_INTERVAL
        show_purchase = (own or is_proc) and task["state"] in ("approved","canceled","deleted") and any(r["state"]=="approved" for r in allowed)
        progress = self.purchases.details(task,records=loaded.purchase(task["id"]) if loaded is not None else None) if show_purchase else None
        if progress and task["state"]=="approved":
            approved_content = decoded_reports[allowed[-1]["version"]]
            summary = approved_content["nodes"]["4"]["data"]
            groups = summary.get("groups", [])
            candidates = order_candidates(groups)
            prices = approved_content["nodes"]["2"]["data"]["lines"]
            progress["supplier_options"] = [{"id":candidate["id"],"name":candidate["name"],
                "prices":{price["line"]:next((row["normalized"] for row in price["rows"]
                          if row["entity_id"]==candidate["id"] and row["normalized"] is not None),None) for price in prices}}
                for candidate in candidates]
        display_id = f"PR-{task['display_number']:06}" if own and task["display_number"] is not None else task["id"]
        return {"id":task["id"],"displayId":display_id,"state":state,"step":step,"input":input_view,"versions":versions,
                "runId":task["run"] if own else None,
                "owner":task["owner"],"canReview":can_review,"stage":current["stage"] if current else None,
                "approvalVersion":approval_version,"approvalSteps":steps,"canRemind":can_remind,"purchase":progress,
                "clarificationRevision":row["updated"] if own and state=="clarify" else None,
                "specQuestions":specification_questions(input_view["lines"]) if own and state=="clarify" else [],
                "error":run["errors"][-1] if state=="failed" and run["errors"] else None,
                "nodes":[{"index":int(index),
                          **{k:node[k] for k in ("status","elapsed_ms","attempts","warnings","model")},
                          "evidence_count":len(node.get("evidence_ids",[]))}
                         for index,node in sorted(run["nodes"].items(),key=lambda item:int(item[0]))]}

    @staticmethod
    def input_view(run):
        data = run["nodes"].get("0",{}).get("data",{})
        first = data.get("lines",[{}])[0] if data.get("lines") else {}
        return {"raw":run["input"],"name":first.get("name",""),"lines":data.get("lines",[]),
                "missing":data.get("missing",[]),"budget":data.get("budget"),"category":run.get("category")}

    def dashboard(self,user):
        store=self.store
        if user["role"] == "requester":
            rows=store.many("SELECT * FROM tasks WHERE org=? AND owner=? AND run!='' ORDER BY seq DESC",user["org"],user["id"])
        elif user["role"] == "reviewer":
            rows=store.many("""SELECT DISTINCT t.* FROM tasks t JOIN reviews r ON t.id=r.task
                            WHERE t.org=? AND t.owner<>? AND r.assignee=? ORDER BY t.seq DESC""",user["org"],user["id"],user["id"])
        elif user["role"] in STAGES:
            rows=store.many("""SELECT DISTINCT t.* FROM tasks t JOIN approval_steps s ON s.task=t.id
                            WHERE t.org=? AND s.stage=? AND (s.assignee=? OR s.actor=?)
                            AND s.state NOT IN ('waiting','skipped') ORDER BY t.seq DESC""",
                            user["org"],user["role"],user["id"],user["id"])
        elif user["role"] in ("procurement","manager"):
            rows=store.many("""SELECT t.* FROM tasks t WHERE t.org=? AND (
                t.state='approved' OR (t.state='pending' AND ?='procurement') OR
                (t.state IN ('canceled','deleted') AND EXISTS (SELECT 1 FROM reports p WHERE p.task=t.id AND p.state='approved')))
                ORDER BY t.seq DESC""",user["org"],user["role"])
        else:
            rows=[]
        loaded = WorkbenchRows(store,rows,purchases=user["role"] in ("requester","procurement"))
        removed = store.many("SELECT kind,record_id FROM personal_removals WHERE org=? AND account=?",user["org"],user["id"])
        removed_mail = {r["record_id"] for r in removed if r["kind"]=="inbox"}
        mail=[{"id":r["id"],"readAt":r["read_at"],**store.read(r["data"])}
              for r in store.many("SELECT * FROM inbox WHERE org=? AND recipient=?",user["org"],user["id"]) if r["id"] not in removed_mail]
        result={"tasks":[data for row in rows if (data:=self.task_data(user,row,loaded=loaded))],"mail":mail,
                "removedHistory":[r["record_id"] for r in removed if r["kind"]=="history"]}
        if user["role"]=="requester":
            result["archivedTasks"] = [task for task in result["tasks"] if task["state"]=="deleted"]
            result["tasks"] = [task for task in result["tasks"] if task["state"]!="deleted"]
        see_all_knowledge = user["role"] in ("admin","procurement")
        docs = [store.doc_from_row(user["org"],row) for row in store.docs(user["org"],active_only=not see_all_knowledge)]
        result["kb"] = docs if see_all_knowledge else [doc for doc in docs if doc["visibility"]=="shared"]
        visible_categories = {doc["collection"] for doc in result["kb"]}
        result["knowledgeCategories"] = [category for category in store.knowledge_categories(user["org"])
                                         if see_all_knowledge or category["id"] in visible_categories]
        result['removedKnowledgeCategories'] = [row['id'] for row in store.many(
            'SELECT id FROM knowledge_category_removals WHERE org=?',user['org'])]
        if user["role"]=="admin":
            result["queue"]=store.many("""SELECT t.id,r.version,r.id AS review_id,r.assignee FROM reviews r JOIN tasks t ON r.task=t.id
                                        WHERE t.org=? AND r.state='pending' AND r.assignee IS NULL
                                        AND NOT EXISTS (SELECT 1 FROM approval_steps s WHERE s.task=r.task AND s.version=r.version)
                                        ORDER BY t.seq DESC""",user["org"])
            result["approvalQueue"]=store.many("""SELECT t.id,t.owner,s.version,s.stage FROM approval_steps s JOIN tasks t ON t.id=s.task
                WHERE t.org=? AND s.state='pending' AND s.assignee IS NULL ORDER BY t.seq DESC""",user["org"])
            result["approvalConfig"]=store.many("SELECT stage,scope,assignee FROM approval_config WHERE org=? ORDER BY stage,scope",user["org"])
            result["reviewers"]=store.many("SELECT id,name FROM accounts WHERE org=? AND role='reviewer' AND active=1 ORDER BY name",user["org"])
            result["routing"]=store.many("SELECT category,reviewer FROM routing WHERE org=? ORDER BY category",user["org"])
            result["accounts"]=store.many("SELECT id,name,role,active FROM accounts WHERE org=? ORDER BY name",user["org"])
        return result
