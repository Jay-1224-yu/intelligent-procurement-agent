import time

import json
import math
from datetime import date, datetime, timedelta

from backend.infrastructure.database import Issue, digest, now, required
from backend.domain.procurement_rules import dec, rounded
from backend.services.workflow import BUSINESS_TZ, emit, query_list
from backend.domain.supplier_terms import record_gaps, supplier_terms
from backend.domain.supplier_risk import order_candidates

STAGES = ("leader", "finance")
STAGE_LABELS = {"leader":"直属领导", "finance":"财务部门", "reviewer":"历史人工复核"}
REVIEW_ROLES = (*STAGES, "reviewer")
PROGRESS = {"queued":"待采购", "processing":"采购中", "ordered":"已下单", "received":"已到货", "completed":"已完成"}
REMINDER_INTERVAL = 300
APPROVAL_TIMEOUT = 48 * 60 * 60


class ApprovalFlow:
    def __init__(self, store):
        self.store = store

    def start_existing_deadlines(self):
        with self.store.transaction():
            self.store.execute("""UPDATE approval_steps SET deadline_at=? WHERE state='pending' AND deadline_at IS NULL
                AND EXISTS (SELECT 1 FROM tasks t WHERE t.id=approval_steps.task AND t.state='pending')""",
                int(time.time())+APPROVAL_TIMEOUT)

    def steps(self, task, version):
        return self.store.many("""SELECT s.*,a.name FROM approval_steps s LEFT JOIN accounts a ON s.assignee=a.id
                                  WHERE s.task=? AND s.version=? ORDER BY CASE s.stage WHEN 'leader' THEN 0 ELSE 1 END""",
                               task,version)

    def assignee(self, org, owner, stage):
        scope = owner if stage == "leader" else "*"
        match = self.store.one("""SELECT a.id FROM approval_config c JOIN accounts a ON a.id=c.assignee
            WHERE c.org=? AND c.stage=? AND c.scope=? AND a.org=c.org AND a.active=1 AND a.role=c.stage AND a.id<>?""",
                               org,stage,scope,owner)
        return match["id"] if match else None

    def create(self, task, version, name):
        store = self.store
        for stage in STAGES:
            assignee = self.assignee(task["org"],task["owner"],stage)
            pending = stage=="leader"
            store.execute("INSERT INTO approval_steps(task,version,stage,assignee,state,deadline_at) VALUES(?,?,?,?,?,?)",
                          task["id"],version,stage,assignee,"pending" if pending else "waiting",
                          int(time.time())+APPROVAL_TIMEOUT if pending else None)
            if stage == "leader":
                self.notify(task,version,stage,assignee,name)

    def notify(self, task, version, stage, assignee, name):
        emit(self.store,task["org"],assignee,"approval_pending",task["id"],version,name,
             f"{STAGE_LABELS[stage]}审批待处理。",event=f"{version}-{stage}")

    def current(self, task, version, *, steps=None):
        return next((row for row in (self.steps(task,version) if steps is None else steps) if row["state"]=="pending"),None)

    def approve(self, user, task, version, step, name, note):
        store = self.store
        store.execute("UPDATE approval_steps SET state='approved',actor=?,decided_at=?,note=? WHERE task=? AND version=? AND stage=?",
                      user["id"] if user else None,now(),store.seal(note),task["id"],version,step["stage"])
        store.audit(user,"approval.approved",task["id"],{"version":version,"stage":step["stage"],"automatic":user is None},org=task["org"])
        if step["stage"]=="leader":
            assignee = self.assignee(task["org"],task["owner"],"finance")
            store.execute("""UPDATE approval_steps SET state='pending',assignee=coalesce(assignee,?),deadline_at=?
                             WHERE task=? AND version=? AND stage='finance' AND state='waiting'""",
                          assignee,int(time.time())+APPROVAL_TIMEOUT,task["id"],version)
            finance = self.current(task["id"],version)
            self.notify(task,version,"finance",finance["assignee"],name)
            return False
        return True

    def close(self, user, task_id, version, state, reason):
        store = self.store
        store.execute("""UPDATE approval_steps SET state=?,actor=?,decided_at=?,note=? WHERE task=? AND version=? AND state='pending'""",
                      state,user["id"],now(),store.seal(reason),task_id,version)
        store.execute("UPDATE approval_steps SET state='skipped' WHERE task=? AND version=? AND state='waiting'",task_id,version)

    def public_steps(self, task, version, *, steps=None):
        return [{"stage":step["stage"],"state":step["state"],
                 "assignee":step["name"] if step["state"]!="waiting" else None,
                 "deadline_at":step["deadline_at"],
                 "automatic":step["state"]=="approved" and step["actor"] is None and step["deadline_at"] is not None,
                 "decided_at":step["decided_at"],"note":self.store.read(step["note"]) if step["note"] else ""}
                for step in (self.steps(task,version) if steps is None else steps)]

    def validate_target(self, org, stage, assignee):
        if stage not in STAGES or not self.store.one(
            "SELECT 1 FROM accounts WHERE id=? AND org=? AND role=? AND active=1",assignee,org,stage):
            raise Issue(400,"请选择本组织对应角色的有效审批账号。")

    def configure(self, operator, stage, scope, assignee):
        store, org = self.store, operator["org"]
        if stage not in STAGES:
            raise Issue(400,"请选择直属领导或财务阶段。")
        if stage == "leader" and not store.one("SELECT 1 FROM accounts WHERE id=? AND org=? AND role='requester' AND active=1",scope,org):
            raise Issue(400,"请选择本组织有效的需求人。")
        scope = scope if stage=="leader" else "*"
        with store.transaction():
            if assignee:
                self.validate_target(org,stage,assignee)
                store.execute("""INSERT INTO approval_config VALUES(?,?,?,?)
                                 ON CONFLICT(org,stage,scope) DO UPDATE SET assignee=excluded.assignee""",org,stage,scope,assignee)
                candidates = store.many("""SELECT t.*,s.version,r.data AS report_data
                    FROM approval_steps s JOIN tasks t ON t.id=s.task
                    JOIN reports r ON r.task=s.task AND r.version=s.version
                    WHERE t.org=? AND s.state IN ('pending','waiting') AND s.assignee IS NULL AND s.stage=?
                    AND (?='*' OR t.owner=?)""",org,stage,scope,scope)
                for task in candidates:
                    store.execute("UPDATE approval_steps SET assignee=? WHERE task=? AND version=? AND stage=?",
                                  assignee,task["id"],task["version"],stage)
                    current = self.current(task["id"],task["version"])
                    if current and current["stage"]==stage:
                        lines = store.read(task["report_data"])["nodes"]["0"]["data"]["lines"]
                        self.notify(task,task["version"],stage,assignee,lines[0]["name"])
            else:
                store.execute("DELETE FROM approval_config WHERE org=? AND stage=? AND scope=?",org,stage,scope)
            store.audit(operator,"approval.configuration",scope,{"stage":stage,"assignee":assignee})

    def remind(self, user, task, version, stage, name, reason=""):
        store = self.store
        step = self.current(task["id"],version)
        if not step or step["stage"]!=stage:
            raise Issue(409,"当前审批阶段已变化，请刷新。","STATE_CONFLICT")
        account = step["assignee"]
        if not account:
            raise Issue(409,"当前阶段尚未分配审批人，请联系组织管理员。")
        epoch = int(time.time())
        if step["reminded_at"] and epoch-step["reminded_at"]<REMINDER_INTERVAL:
            raise Issue(409,"本阶段最近已发送催审，请稍后再试。","REMINDER_LIMIT")
        store.execute("UPDATE approval_steps SET reminded_at=? WHERE task=? AND version=? AND stage=?",epoch,task["id"],version,stage)
        note = f"{user['name']} 提醒处理{STAGE_LABELS[stage]}审批。"
        if reason:
            note += f"\n催审原因：{reason}"
        emit(store,task["org"],account,"approval_reminder",task["id"],version,name,note,event=f"{version}-{stage}-{epoch}")
        store.audit(user,"approval.reminded",task["id"],{"version":version,"stage":stage,"recipient":account,"reason":reason})


class PurchaseProgress:
    def __init__(self, store):
        self.store = store

    def team(self, org):
        return self.store.many("SELECT id FROM accounts WHERE org=? AND role='procurement' AND active=1",org)

    def start(self, task, version, name, *, two_level):
        self.store.execute("INSERT OR IGNORE INTO procurement_progress VALUES(?,?,?)",task["id"],"queued",now())
        if two_level:
            emit(self.store,task["org"],task["owner"],"approval_completed",task["id"],version,name)
        for member in self.team(task["org"]):
            emit(self.store,task["org"],member["id"],"procurement_ready",task["id"],version,name)

    def details(self, task, *, records=None):
        if records is None:
            state = self.store.one("SELECT status,updated FROM procurement_progress WHERE task=?",task["id"])
            events = self.store.many("""SELECT e.seq,e.kind,e.at,e.subject,e.data,a.name FROM procurement_events e
                                       JOIN accounts a ON a.id=e.actor WHERE e.task=? ORDER BY e.seq""",task["id"])
            order = self.store.one("SELECT o.*,a.name,a.active,a.role FROM procurement_orders o LEFT JOIN accounts a ON a.id=o.assignee WHERE o.task=?", task["id"])
        else:
            state,events,order = records
        return {"status":state["status"] if state else "queued","updated":state["updated"] if state else task["updated"],
                "assignee":order["assignee"] if order else None, "assignee_name":order["name"] if order else None,
                "assignee_active":bool(order and order["active"] and order["role"]=="procurement"),
                "revision":order["revision"] if order else 0, "order":self.store.read(order["data"]) if order else {},
                "events":[{key:r[key] for key in ("seq","kind","at","subject","name")} | self.store.read(r["data"]) for r in events]}

    def update(self, user, task, version, name, action, payload):
        if task["state"]!="approved":
            raise Issue(409,"两级审批通过后才能办理或追问采购。")
        own = user["role"]=="requester" and task["owner"]==user["id"]
        if not (own if action=="question" else user["role"]=="procurement" and action in ("claim","progress","reply")):
            raise Issue(403,"当前账号无权执行该采购操作。","FORBIDDEN")
        store = self.store
        idem = payload.get("idempotency_key")
        signature = digest(json.dumps({"action":action,"payload":payload},sort_keys=True,ensure_ascii=False))
        if idem:
            idem = required(idem,"提交编号",100)
            prior = store.one("SELECT * FROM procurement_requests WHERE task=? AND actor=? AND idem=?",task["id"],user["id"],idem)
            if prior:
                if prior["signature"] != signature:
                    raise Issue(409,"相同提交编号的内容已变化。","IDEMPOTENCY_CONFLICT")
                return prior["event"]
        current = self.details(task)
        if action in ("claim","progress"):
            if type(payload.get("revision")) is not int or payload["revision"] != current["revision"]:
                raise Issue(409,"采购记录已更新，请刷新后操作。","STATE_CONFLICT")
            if current["status"] == "completed":
                raise Issue(409,"采购已完成，进度记录已锁定。","STATE_CONFLICT")
        if action in ("claim","progress","reply"):
            assignee = current["assignee"]
            active = assignee and store.one("SELECT 1 FROM accounts WHERE id=? AND org=? AND role='procurement' AND active=1",assignee,task["org"])
            if active and assignee != user["id"]:
                raise Issue(403,"请由本任务的采购经办人处理。","FORBIDDEN")
            if action == "reply" and not active:
                raise Issue(409,"请先认领采购任务再回复。","STATE_CONFLICT")
        note = required(payload.get("note") or ("已认领采购任务。" if action=="claim" else None),"问题" if action=="question" else "说明",800)
        subject = None
        data = {"note":note}
        timestamp = now()
        if action == "reply":
            subject = payload.get("subject")
            if type(subject) is not int or not store.one(
                "SELECT 1 FROM procurement_events WHERE seq=? AND task=? AND kind='question'",subject,task["id"]):
                raise Issue(404,"找不到可回复的采购问题。","NOT_FOUND")
            if store.one("SELECT 1 FROM procurement_events WHERE task=? AND subject=? AND kind='reply'",task["id"],subject):
                raise Issue(409,"该问题已经回复，请刷新。","ALREADY_ANSWERED")
        order = dict(current["order"])
        if action == "progress":
            status = payload.get("status")
            if not isinstance(status,str) or status not in PROGRESS:
                raise Issue(400,"请选择有效的采购进度。")
            transitions = {"queued":"processing","processing":"ordered","ordered":"received","received":"completed"}
            if transitions.get(current["status"]) != status:
                raise Issue(409,"请按待采购、采购中、已下单、已到货、已完成依次办理。","STATE_CONFLICT")
            if status in ("received","completed") and not order.get("number"):
                order = self.validate_order(task,version,payload.get("order"),historical=True)
                if status == "completed":
                    order["received_on"] = self.check_date(payload.get("received_on"),"实际到货日期")
                    if order["received_on"] < order["ordered_on"]:
                        raise Issue(400,"到货日期须在下单日期当天或之后。")
                    order["receipt_note"] = required(payload.get("receipt_note"),"到货核对记录",800)
            if status == "ordered":
                order = self.validate_order(task,version,payload.get("order"))
            elif status == "received":
                order["received_on"] = self.check_date(payload.get("received_on"),"实际到货日期")
                if order.get("ordered_on") and order["received_on"] < order["ordered_on"]:
                    raise Issue(400,"实际到货日期须在下单日期当天或之后。")
                order["receipt_note"] = required(payload.get("receipt_note"),"到货核对记录",800)
            elif status == "completed":
                order["accepted_on"] = self.check_date(payload.get("accepted_on"),"验收日期")
                if not order.get("received_on") or order["accepted_on"] < order["received_on"]:
                    raise Issue(400,"请补齐到货记录，验收日期须在到货当天或之后。")
                order["acceptance"] = required(payload.get("acceptance"),"验收结果",800)
                order["accepted_by"] = user["name"]
            store.execute("""INSERT INTO procurement_progress VALUES(?,?,?)
                             ON CONFLICT(task) DO UPDATE SET status=excluded.status,updated=excluded.updated""",
                          task["id"],status,timestamp)
            data["status"] = status
        if action in ("claim","progress"):
            store.execute("""INSERT INTO procurement_orders VALUES(?,?,?,?) ON CONFLICT(task)
                DO UPDATE SET assignee=excluded.assignee,revision=excluded.revision,data=excluded.data""",
                task["id"],user["id"],current["revision"]+1,store.seal(order))
            data["revision"] = current["revision"]+1
        event = store.execute("INSERT INTO procurement_events(task,kind,actor,at,subject,data) VALUES(?,?,?,?,?,?)",
                              task["id"],action,user["id"],timestamp,subject,store.seal(data)).lastrowid
        recipients = [r["id"] for r in self.team(task["org"])] if action=="question" else [task["owner"]]
        for recipient in recipients:
            emit(store,task["org"],recipient,"purchase_"+action,task["id"],version,name,note,event=f"{version}-{event}")
        store.audit(user,"purchase."+action,task["id"],{"version":version,"event":event})
        if idem:
            store.execute("INSERT INTO procurement_requests VALUES(?,?,?,?,?)",task["id"],user["id"],idem,signature,event)
        return event

    @staticmethod
    def check_date(value,label):
        try:
            parsed = date.fromisoformat(value)
        except (ValueError, TypeError):
            raise Issue(400,f"请填写有效的{label}。") from None
        if parsed > datetime.now(BUSINESS_TZ).date():
            raise Issue(400,f"{label}不能晚于今天。")
        return parsed.isoformat()

    def validate_order(self, task, version, payload, *, historical=False):
        if not isinstance(payload,dict):
            raise Issue(400,"请填写供应商、订单、成交金额与交期。")
        report = self.store.one("SELECT data FROM reports WHERE task=? AND version=?",task["id"],version)
        content = self.store.read(report["data"])
        demand = content["nodes"]["0"]["data"]
        summary = content["nodes"]["4"]["data"]
        supplier = required(payload.get("supplier_id"),"最终供应商编号",100)
        groups = summary.get("groups", [])
        if not any(candidate["id"]==supplier for candidate in order_candidates(groups)):
            raise Issue(400,"请选择能够覆盖全部采购明细的入围供应商，或重新分析采购需求。")
        queries = query_list(demand,"下单检查")
        for group, query in zip(groups, queries):
            candidate = next(c for c in group["candidates"] if c["id"]==supplier)
            records = []
            for record in candidate["records"]:
                ref = content.get("evidence",{}).get(record.get("evidence"))
                document = self.store.doc(task["org"],ref) if ref else None
                records.append({**record, **supplier_terms(document["body"] if document else "",record)})
            if not any(not record_gaps(record,query) for record in records):
                raise Issue(409,"供应商供货、交期或售后条件未满足需求，请重新分析。","SUPPLIER_CONSTRAINT")
        number = required(payload.get("number"),"采购订单号",100)
        basis = required(payload.get("contract_reference"),"合同或正式报价编号",240)
        selection = required(payload.get("selection_reason"),"供应商选择理由",800)
        try:
            expected = date.fromisoformat(payload.get("expected_on"))
        except (ValueError,TypeError):
            raise Issue(400,"请填写有效的预计到货日期。") from None
        items = payload.get("items")
        if not isinstance(items,list) or len(items) != len(demand["lines"]):
            raise Issue(400,"请逐项填写成交单价与采购数量。")
        by_line = {str(item.get("line")):item for item in items if isinstance(item,dict)}
        normalized, total = [], dec(0)
        for line in demand["lines"]:
            item = by_line.get(line["id"],{})
            qty, price = item.get("quantity"), item.get("unit_price")
            if (type(qty) not in (int,float) or type(price) not in (int,float) or not math.isfinite(qty)
                    or not math.isfinite(price) or qty != line["quantity"] or price <= 0 or price > 1e9):
                raise Issue(400,"采购数量须与报告一致，含税到货单价须为有效正数。")
            total += rounded(dec(qty)*dec(price))
            normalized.append({"line":line["id"],"name":line["name"],"quantity":qty,"unit":line["unit"],"unit_price":price})
        budget = demand.get("budget")
        if budget and budget["comparable"] and total > dec(budget["amount"]):
            raise Issue(409,"成交总金额超出审批预算，请修订需求并重新审批。","BUDGET_EXCEEDED")
        ordered_on = self.check_date(payload.get("ordered_on"),"原下单日期") if historical else datetime.now(BUSINESS_TZ).date().isoformat()
        if expected < date.fromisoformat(ordered_on):
            raise Issue(400,"预计到货日期不能早于下单日期。")
        start = datetime.fromisoformat(content["received_at"]).astimezone(BUSINESS_TZ).date()
        for line, query in zip(demand["lines"],queries):
            if query["max_lead_days"] is None:
                continue
            days = (expected-start).days
            if "工作日" in line["delivery"]:
                days = sum((start+timedelta(days=n)).weekday()<5 for n in range(1,days+1))
            if days > query["max_lead_days"]:
                raise Issue(409,"预计到货日期超过需求交期，请修订需求并重新审批。","DELIVERY_EXCEEDED")
        name = next(c["name"] for c in groups[0]["candidates"] if c["id"]==supplier)
        return {"supplier_id":supplier,"supplier_name":name,"number":number,"report_version":version,
                "contract_reference":basis,"selection_reason":selection,"items":normalized,"total":float(total),
                "expected_on":expected.isoformat(),"ordered_on":ordered_on}
