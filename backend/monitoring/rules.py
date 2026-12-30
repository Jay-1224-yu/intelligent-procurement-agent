"""Deterministic detection; expected business refusals are not incidents."""
from datetime import datetime
import re
import time
from zoneinfo import ZoneInfo


def probe_result(store, name, ok, detail, settings, at=None, *, severity="error"):
    at = time.time() if at is None else at
    previous = store.db.execute("SELECT failures,successes FROM probes WHERE name=?", (name,)).fetchone()
    failures = (previous["failures"] if previous else 0) + 1 if not ok else 0
    successes = (previous["successes"] if previous else 0) + 1 if ok else 0
    store.db.execute("""INSERT INTO probes VALUES(?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET
        status=excluded.status,failures=excluded.failures,successes=excluded.successes,
        checked_at=excluded.checked_at,detail=excluded.detail""",
        (name, "healthy" if ok else "failing", failures, successes, at, store.seal(detail)))
    if failures >= settings.failure_threshold:
        return store.record(name, "DEPENDENCY_UNAVAILABLE", name + " 检查异常", detail,
                            at=at, severity=severity, cooldown=settings.cooldown)
    if successes >= settings.recovery_threshold:
        store.resolve_scope(name, "DEPENDENCY_UNAVAILABLE", at=at)


def event_time(record):
    try:
        value = datetime.fromisoformat(record.get("ts", ""))
        return (value if value.tzinfo else value.replace(tzinfo=ZoneInfo("Asia/Shanghai"))).timestamp()
    except (ValueError, TypeError):
        return time.time()


def stable_message(message):
    message = re.sub(r"\b[0-9a-f]{12,64}\b", "<id>", str(message))
    message = re.sub(r"\b\d+\b", "<n>", message)
    return message[:500]


def coalesce_errors(records):
    """Join the stack and the terminal event of one request/node, avoiding two alerts."""
    terminal = {}
    for record in records:
        trace = record.get("trace_id")
        if trace and trace != "-" and record.get("event") in ("http.request", "agent.node_failed"):
            domain = "http" if record["event"] == "http.request" else "agent"
            terminal[(trace, domain)] = record
    result = []
    for record in records:
        target = terminal.get((record.get("trace_id"), record.get("domain")))
        if target is not None and target is not record and record.get("level") in ("ERROR", "CRITICAL"):
            # Other structured events can describe independent failures. Only fold
            # the generic stack line or the matching HTTP exception handler.
            if not record.get("event") or record.get("event") == "http.business_issue":
                target.setdefault("detail", []).extend(record.get("detail", []))
                for key in ("exc", "code", "reason"):
                    if key in record.get("fields", {}):
                        target.setdefault("fields", {}).setdefault(key, record["fields"][key])
                continue
        result.append(record)
    return result


def log_incident(store, record, settings, at=None):
    event = record.get("event", "")
    fields = record.get("fields", {})
    if event.startswith("monitor.") or record.get("logger", "").startswith("procurement.monitor"):
        return
    if event == "http.request":
        status = int(fields.get("status", 0))
        if status < 500 and float(fields.get("elapsed_ms", 0)) < settings.slow_ms:
            return
        if 400 <= status < 500:
            return
        component = "api"
        code = "HTTP_5XX" if status >= 500 else "HTTP_SLOW"
        title = "接口发生服务错误" if status >= 500 else "接口响应超过时间预算"
        path = re.sub(r"(?<=/)(?:[0-9a-f]{12,64}|[0-9a-f-]{36}|PR-\d+|\d+)(?=/|$)", ":id", str(fields.get("path", "")))
        scope = str(fields.get("method", "")) + " " + path
        severity = "error" if status >= 500 else "warning"
    elif event == "frontend.error":
        component, code, title, severity = "frontend", str(fields.get("kind", "JAVASCRIPT_ERROR")), "浏览器运行异常", "error"
        scope = stable_message(fields.get("message", "")) + str(fields.get("source", ""))
    elif event in ("agent.node_failed", "agent.retrieval_degraded", "agent.node_abandoned"):
        component, code = "workflow", str(fields.get("code") or event.upper().replace(".", "_"))
        title, severity = "采购 Agent 执行异常", "error" if event == "agent.node_failed" else "warning"
        scope = str(fields.get("stage", ""))
    elif record.get("level") in ("ERROR", "CRITICAL"):
        component, code, title, severity = "backend", event or "UNHANDLED_ERROR", "后端运行异常", "error"
        scope = record.get("logger", "") + stable_message(record.get("msg", ""))
    else:
        return
    # Keep diagnostic evidence compact; never add request bodies or knowledge text.
    allowed = ("method", "path", "status", "elapsed_ms", "code", "reason", "stage", "run", "task", "org",
               "kind", "source", "message", "stack", "line", "column", "retryable", "attempts")
    detail = {key: fields[key] for key in allowed if key in fields}
    detail.update(trace_id=record.get("trace_id", ""), event=event, logger=record.get("logger", ""),
                  message=str(record.get("msg", ""))[:1500], stack=str(fields.get("stack") or fields.get("exc") or "\n".join(record.get("detail", [])))[:6000])
    identifier = store.record(component, code[:100], title, detail, scope=scope, severity=severity, at=at,
                              cooldown=settings.cooldown)
    if (settings.code_repair_enabled and settings.ai_enabled and settings.repair_enabled and detail["stack"]
            and (code == "HTTP_5XX" or component in ("backend", "workflow")) and component != "frontend"):
        from backend.monitoring.code_jobs import enqueue
        enqueue(store, identifier, detail["stack"])
    return identifier


def inspect_runs(store, rows, settings, at=None):
    at = time.time() if at is None else at
    stalled = set()
    for row in rows:
        try:
            updated = datetime.fromisoformat(row["updated"])
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=ZoneInfo("UTC"))
            age = at - updated.timestamp()
        except (ValueError, TypeError, KeyError):
            continue
        if age < settings.stage_timeout:
            continue
        stalled.add(store.record("workflow", "RUN_STALLED", "采购任务长时间无进展",
            {"run": row["id"], "task": row["task"], "stage": row["step"], "age_seconds": round(age),
             "lease_expired": row["expires"] is not None and row["expires"] < at},
            scope=row["id"], at=at, cooldown=settings.cooldown))
    for row in store.db.execute("SELECT id FROM incidents WHERE component='workflow' AND code='RUN_STALLED' AND state!='resolved'").fetchall():
        if row["id"] not in stalled:
            store.resolve(row["id"], at=at)
    store.put("run_progress", [{key: row[key] for key in ("id", "task", "state", "step", "updated", "expires")} for row in rows[:100]])
