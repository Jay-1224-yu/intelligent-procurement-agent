import asyncio
import logging
import math
import os
import re
import time
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from backend.services.business import Procurement
from backend.infrastructure.database import Issue, Store, digest, now, required
from backend.services.markdown_knowledge import import_markdown
from backend.services.document_upload import EXTENSIONS, MAX_UPLOAD_BYTES, clean_filename, extension_of, import_document
from backend.services.upload_jobs import CHUNK_BYTES, UploadJobs
from backend.infrastructure.upload_limits import UploadSizeLimit
from backend.infrastructure.model_services import ModelIssue, Models
from backend.domain.procurement_rules import Knowledge
from backend.services.report_output import MIME, report_view, word_report
from backend.logging_setup import configure_logging, event, trace
from backend.runtime_logs import DOMAINS, MAX_LIMIT, read_logs
from backend.settings import FRONTEND_DIR
from backend.monitoring.api import bridge as monitoring_bridge, install_routes as install_monitoring_routes
from backend.monitoring.launcher import start_monitor_if_needed
from backend.monitoring.settings import monitor_dir


ROOT = FRONTEND_DIR
COOKIE = "procurement_session"
DEMO_ROLES = ("admin", "requester", "leader", "finance", "procurement")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
log = logging.getLogger("procurement.api")
ACCESS_LOG_PATHS = ("/api/health", "/api/demo-accounts", "/api/operations", "/api/runtime-logs", "/api/monitoring")
REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,64}")
TRACE_ID = re.compile(r"[A-Za-z0-9._:-]{1,64}")


class Login(BaseModel):
    account: str
    password: str


class DemoPassword(BaseModel):
    account: str


class Submission(BaseModel):
    raw: str
    idempotency_key: str
    collection: str | None = None


class Revision(BaseModel):
    rev: int
    active: bool


class DeleteConfirmation(BaseModel):
    confirmed: Literal[True]


class DeleteReadMessages(DeleteConfirmation):
    mode: Literal['all_read', 'selected']
    ids: list[str] = Field(default_factory=list, max_length=1000)


class DeleteKnowledgeCategory(DeleteConfirmation):
    revision: str = Field(min_length=64,max_length=64)


class SaveKnowledge(Knowledge):
    rev: int | None = None


class KnowledgeCategory(BaseModel):
    name: str
    group: str = ""


class Assignment(BaseModel):
    version: int
    account: str


class Routing(BaseModel):
    category: str
    account: str | None = None
    confirmed: Literal[True] | None = None


class NewAccount(BaseModel):
    account: str
    name: str
    role: str
    password: str


class ChangedAccount(BaseModel):
    role: str
    active: bool


class ApprovalSetting(BaseModel):
    stage: str
    scope: str = "*"
    account: str | None = None
    confirmed: Literal[True] | None = None


class ClarificationReferenceRequest(BaseModel):
    revision: str


class UploadSession(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(strict=True, gt=0)
    split_method: str = "current"
    category_id: str | None = Field(default=None, max_length=100)
    category_name: str | None = Field(default=None, max_length=40)
    group_name: str | None = Field(default=None, max_length=40)


def make_app(path=None, model_factory=Models, *, start_worker=True, autostart_monitor=False, offline_demo=False):
    if offline_demo and path is None:
        raise ValueError("An offline demo requires a dedicated data directory")
    # Cookies are scoped to hosts, not ports. Keep parallel sessions independent.
    session_cookie = "procurement_offline_session" if offline_demo else COOKIE
    monitoring_directory = monitor_dir(path)
    @asynccontextmanager
    async def lifespan(app):
        store, models = Store(path), model_factory()
        app.state.store = store
        app.state.core = Procurement(store,models)
        app.state.core.approvals.start_existing_deadlines()
        app.state.uploads = UploadJobs(store, models)
        upload_worker = asyncio.create_task(app.state.uploads.worker())
        stop = asyncio.Event()
        workers = [asyncio.create_task(app.state.core.worker(stop)) for _ in range(2)] if start_worker else []
        approval_worker = asyncio.create_task(app.state.core.approval_worker(stop)) if start_worker else None
        monitor_bridge = asyncio.create_task(monitoring_bridge(app.state.core, monitoring_directory, stop, workers))
        try:
            if autostart_monitor and path is None and start_worker:
                start_monitor_if_needed(monitoring_directory)
            yield
        finally:
            stop.set()
            monitor_bridge.cancel()
            await asyncio.gather(monitor_bridge, return_exceptions=True)
            upload_worker.cancel()
            await asyncio.gather(upload_worker, return_exceptions=True)
            for job in workers:
                job.cancel()
            if workers:
                await asyncio.gather(*workers,return_exceptions=True)
            if approval_worker:
                await approval_worker
            store.execute("UPDATE runs SET lease=NULL,expires=NULL WHERE state='running' AND expires<?", int(time.time()))
            await models.close()
            store.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(UploadSizeLimit, limit=MAX_UPLOAD_BYTES+250_000)

    def secure_response(request, response):
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["Content-Security-Policy"]="default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"]="no-store"
        return response

    @app.middleware("http")
    async def security(request, call_next):
        path = request.url.path
        if path.startswith("/api/") and request.method not in ("GET","HEAD","OPTIONS"):
            origin = request.headers.get("origin")
            valid_origin = os.getenv("PUBLIC_ORIGIN") or f"{request.url.scheme}://{request.url.netloc}"
            if (origin and origin.rstrip("/") != valid_origin.rstrip("/")) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"message":"阻止了跨站请求。","code":"CROSS_SITE"},403)
            size = request.headers.get("content-length","0")
            max_size = MAX_UPLOAD_BYTES + 250_000 if path in ("/api/knowledge/import-markdown", "/api/knowledge/import-file") else 128_000
            if path.startswith("/api/knowledge/uploads/") and "/parts/" in path:
                max_size = CHUNK_BYTES
            if not size.isdigit() or int(size) > max_size:
                return JSONResponse({"message":"请求体超出限制。","code":"PAYLOAD_TOO_LARGE"},413)
        return secure_response(request, await call_next(request))

    @app.middleware("http")
    async def access_log(request, call_next):
        """Outermost wrapper: every request gets a correlation id and one access line."""
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if REQUEST_ID.fullmatch(incoming) else uuid4().hex[:12]
        started = time.perf_counter()
        with trace(rid):
            try:
                response = await call_next(request)
            except Exception:
                log.exception("请求处理失败 %s %s", request.method, request.url.path)
                response = secure_response(request, JSONResponse(
                    {"message":"服务暂时不可用，请稍后重试。","code":"INTERNAL_ERROR"}, 500))
            elapsed = round((time.perf_counter()-started)*1000)
            response.headers["X-Request-Id"] = rid
            if request.url.path not in ACCESS_LOG_PATHS or response.status_code >= 400:
                user = getattr(request.state, "user", None)
                event(log, "http.request", logging.INFO if response.status_code < 500 else logging.ERROR,
                      method=request.method, path=request.url.path, status=response.status_code,
                      elapsed_ms=elapsed, account=user and user["id"], org=user and user["org"])
            return response

    @app.exception_handler(Issue)
    async def business_issue(request, error):
        if error.status in (403,404) and getattr(request.state,"user",None):
            request.app.state.store.audit(request.state.user,"access.denied",request.url.path)
        user = getattr(request.state,"user",None)
        event(log, "http.business_issue", logging.ERROR if error.status >= 500 else logging.INFO,
              method=request.method, path=request.url.path, status=error.status, code=error.code,
              account=user and user["id"])
        return JSONResponse({"message":error.message,"code":error.code},error.status)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request,error):
        fields = [".".join(str(v) for v in e["loc"] if v != "body") for e in error.errors()[:8]]
        messages = [e["msg"].removeprefix("Value error, ") for e in error.errors()[:8] if e["type"]=="value_error"]
        return JSONResponse({"message":"请检查输入。" + (" 字段："+"、".join(fields) if fields else "")
                             + (" "+"；".join(messages) if messages else ""),"code":"INVALID_INPUT"},422)

    def core(request):
        return request.app.state.core

    def signed_in(request, roles=None):
        user = request.app.state.store.user(request.cookies.get(session_cookie))
        if not user:
            raise Issue(401,"请先登录采购工作台。","LOGIN_REQUIRED")
        request.state.user=user
        if roles:
            core(request).access(user, roles)
        return user

    install_monitoring_routes(app, signed_in, monitoring_directory)

    @app.get("/")
    @app.get("/index.html")
    async def index():
        return FileResponse(ROOT/"index.html",headers={"Cache-Control":"no-cache"})

    @app.get("/assets/{name}")
    async def assets(name:str):
        if name not in ("app.js","ui.css"):
            raise Issue(404,"找不到页面资源。")
        return FileResponse(ROOT/name,headers={"Cache-Control":"no-cache"})

    @app.get("/ui.css")
    async def stylesheet():
        return FileResponse(ROOT/"ui.css",headers={"Cache-Control":"no-cache"})

    @app.get("/api/health")
    async def health(request:Request):
        return {"status":"ok"}

    def available_demo_accounts(request):
        public_origin = os.getenv("PUBLIC_ORIGIN")
        if (request.url.hostname not in LOCAL_HOSTS or not request.client or request.client.host not in LOCAL_HOSTS
                or (public_origin and urlsplit(public_origin).hostname not in LOCAL_HOSTS)):
            return []
        rows = request.app.state.store.many(
            "SELECT id,role FROM accounts WHERE org=? AND active=1", "printer-demo")
        available = {row["id"]:row for row in rows}
        result = []
        for role in DEMO_ROLES:
            account = available.get(f"printer-demo-{role}")
            if account and account["role"] == role:
                result.append(account)
        return result

    @app.get("/api/demo-accounts")
    async def demo_accounts(request:Request):
        if offline_demo:
            from backend.demo import DEMO_ACCOUNTS
            return [{"id": name, "role": role, "offline": True}
                    for name, (role, _) in DEMO_ACCOUNTS.items()]
        return available_demo_accounts(request)

    @app.post("/api/demo-accounts/password")
    async def demo_password(payload:DemoPassword,request:Request):
        if offline_demo:
            raise Issue(404,"请使用演示初始化时终端显示的密码。","DEMO_PASSWORD_UNAVAILABLE")
        entry = next((a for a in available_demo_accounts(request) if a["id"]==payload.account),None)
        local_data = os.getenv("LOCALAPPDATA")
        if not entry or not local_data:
            raise Issue(404,"演示密码不可用，请手动输入。","DEMO_PASSWORD_UNAVAILABLE")
        filename = "printer-demo-login.txt" if entry["role"]=="admin" else "printer-demo-approval-accounts.txt"
        try:
            lines = (Path(local_data)/"ProcurementWorkbench"/filename).read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            lines = []
        for line, following in zip(lines,lines[1:]):
            if line == f"账号：{entry['id']}" and following.startswith("密码："):
                password = following.removeprefix("密码：")
                if 12<=len(password)<=128:
                    return {"password":password}
        raise Issue(404,"演示密码不可用，请手动输入。","DEMO_PASSWORD_UNAVAILABLE")

    @app.post("/api/login")
    async def login(payload:Login,request:Request,response:Response):
        peer = request.client.host if request.client else "local"
        token,user = request.app.state.store.login(payload.account,payload.password,peer)
        event(log, "auth.login", account=user["id"], org=user["org"], role=user["role"], peer=peer)
        secure = request.url.scheme == "https" or urlsplit(os.getenv("PUBLIC_ORIGIN","")).scheme=="https"
        response.set_cookie(session_cookie,token,max_age=43200,httponly=True,samesite="strict",secure=secure,path="/")
        return user

    @app.post("/api/logout")
    async def logout(request:Request,response:Response):
        token = request.cookies.get(session_cookie)
        user = request.app.state.store.user(token) if token else None
        if token:
            request.app.state.store.execute("DELETE FROM sessions WHERE token=?",digest(token))
        event(log, "auth.logout", account=user and user["id"], org=user and user["org"],
              role=user and user["role"], outcome="signed_out" if user else "anonymous")
        response.delete_cookie(session_cookie,path="/")
        return {"ok":True}

    @app.get("/api/session")
    async def session(request:Request):
        return signed_in(request)

    @app.get("/api/workbench")
    async def workbench(request:Request):
        return core(request).dashboard(signed_in(request))

    @app.post("/api/tasks",status_code=202)
    async def submit(payload:Submission,request:Request):
        return core(request).submit(signed_in(request),payload.raw,payload.idempotency_key,payload.collection)

    @app.post("/api/tasks/{task_id}/action/{action}")
    async def task_action(task_id:str,action:str,payload:dict,request:Request):
        return core(request).task_action(signed_in(request),task_id,action,payload)

    @app.post("/api/tasks/bulk-delete")
    async def delete_tasks(payload:dict,request:Request):
        return core(request).delete_tasks(signed_in(request),payload.get("ids"),payload.get("confirmed"))

    @app.post("/api/tasks/{task_id}/clarification-reference")
    async def request_clarification_reference(task_id:str,payload:ClarificationReferenceRequest,request:Request):
        return await core(request).clarification_reference(signed_in(request),task_id,payload.revision)

    @app.post("/api/tasks/{task_id}/review/{action}")
    async def review_action(task_id:str,action:str,payload:dict,request:Request):
        return core(request).review_action(signed_in(request),task_id,action,payload)

    @app.post("/api/tasks/{task_id}/assignment")
    async def assign(task_id:str,payload:Assignment,request:Request):
        core(request).assign(signed_in(request),task_id,payload.version,payload.account)
        return {"ok":True}

    @app.put("/api/routing")
    async def route(payload:Routing,request:Request):
        user=signed_in(request,("admin",))
        if not payload.account and payload.confirmed is not True:
            raise Issue(422,"请勾选确认后再移除品类规则。","CONFIRMATION_REQUIRED")
        core(request).routing(user,payload.category,payload.account)
        return {"ok":True}

    @app.put("/api/approval-settings")
    async def adjust_approval(payload:ApprovalSetting,request:Request):
        user=signed_in(request,("admin",))
        if not payload.account and payload.confirmed is not True:
            raise Issue(422,"请勾选确认后再移除审批配置。","CONFIRMATION_REQUIRED")
        core(request).approvals.configure(user,payload.stage,payload.scope,payload.account)
        return {"ok":True}

    @app.post("/api/tasks/{task_id}/remind")
    async def remind(task_id:str,payload:dict,request:Request):
        return core(request).remind(signed_in(request),task_id,payload)

    @app.post("/api/tasks/{task_id}/purchase/{action}")
    async def purchase_action(task_id:str,action:str,payload:dict,request:Request):
        return core(request).purchase_action(signed_in(request),task_id,action,payload)

    @app.post("/api/accounts",status_code=201)
    async def add_account(payload:NewAccount,request:Request):
        user=signed_in(request,("admin",))
        request.app.state.store.add_account(payload.account,user["org"],payload.role,payload.name,payload.password,operator=user)
        return {"ok":True}

    @app.patch("/api/accounts/{account}")
    async def change_account(account:str,payload:ChangedAccount,request:Request):
        user=signed_in(request,("admin",))
        request.app.state.store.change_account(user,account,payload.role,payload.active)
        return {"ok":True}

    @app.get("/api/tasks/{task_id}/reports/{version}")
    async def report(task_id:str,version:int,request:Request):
        user=signed_in(request)
        return report_view(*core(request).report(user,task_id,version),user)

    @app.get("/api/tasks/{task_id}/reports/{version}/evidence/{evidence_id}")
    async def evidence(task_id:str,version:int,evidence_id:str,request:Request):
        return core(request).evidence(signed_in(request),task_id,version,evidence_id)

    @app.get("/api/tasks/{task_id}/reports/{version}/word")
    async def word(task_id:str,version:int,request:Request,formal:bool=False):
        user=signed_in(request)
        entry,content,review=core(request).report(user,task_id,version)
        if formal and entry["state"]!="approved":
            raise Issue(409,"正式报告须完成审批后才能导出。","NOT_APPROVED")
        doc=word_report(report_view(entry,content,review,user))
        request.app.state.store.audit(user,"report.exported",task_id,{"version":version,"state":entry["state"]})
        suffix="formal" if entry["state"]=="approved" else "draft"
        return Response(doc,media_type=MIME,headers={"Content-Disposition":f'attachment; filename="{task_id}-V{version}-{suffix}.docx"'})

    @app.delete("/api/history/{task_id}/{version}")
    async def delete_history(task_id:str,version:int,payload:DeleteConfirmation,request:Request):
        core(request).remove_personal_record(signed_in(request),"history",task_id,version=version)
        return {"ok":True}

    @app.delete("/api/inbox/read")
    async def delete_read_messages(payload:DeleteReadMessages,request:Request):
        if (payload.mode == 'selected') != bool(payload.ids):
            raise Issue(400,"请选择已读消息，或使用删除全部已读。")
        result=core(request).remove_read_messages(signed_in(request),payload.ids if payload.mode=='selected' else None)
        return {"ok":True,**result}

    @app.delete("/api/inbox/{message_id}")
    async def delete_message(message_id:str,payload:DeleteConfirmation,request:Request):
        core(request).remove_personal_record(signed_in(request),"inbox",message_id)
        return {"ok":True}

    @app.post("/api/inbox/read")
    async def read_messages(payload:dict,request:Request):
        user=signed_in(request)
        store=request.app.state.store
        visible = """NOT EXISTS (SELECT 1 FROM personal_removals r
                     WHERE r.org=inbox.org AND r.account=inbox.recipient AND r.kind='inbox' AND r.record_id=inbox.id)"""
        if payload.get("all") is True:
            store.execute(f"UPDATE inbox SET read_at=? WHERE recipient=? AND org=? AND read_at IS NULL AND {visible}",now(),user["id"],user["org"])
        elif isinstance(payload.get("id"),str):
            if not store.execute(f"UPDATE inbox SET read_at=coalesce(read_at,?) WHERE id=? AND recipient=? AND org=? AND {visible}",
                                 now(),payload["id"],user["id"],user["org"]).rowcount:
                raise Issue(404,"找不到消息。","NOT_FOUND")
        else:
            raise Issue(400,"请选择消息。")
        return {"ok":True}

    def current_doc(store,user,doc_id):
        current=next((d for d in store.docs(user["org"]) if d["id"]==doc_id),None)
        if not current:
            raise Issue(404,"找不到知识库资料。","NOT_FOUND")
        return current

    @app.post("/api/knowledge/categories",status_code=201)
    async def create_knowledge_category(payload:KnowledgeCategory, request:Request):
        user=signed_in(request,("procurement",))
        store=request.app.state.store
        name=required(unicodedata.normalize("NFKC",payload.name),"分类名称",40)
        identifier="category-"+uuid4().hex[:16]
        with store.transaction():
            if any(category["name"].casefold()==name.casefold() for category in store.knowledge_categories(user["org"])):
                raise Issue(409,"此知识库分类已存在。","CATEGORY_EXISTS")
            group = required(unicodedata.normalize("NFKC",payload.group),"分类分组",40) if payload.group.strip() else ""
            store.execute("INSERT INTO knowledge_categories VALUES(?,?,?,?)",user["org"],identifier,name,group)
            store.audit(user,"knowledge.category_created",identifier,{"name":name,"group":group})
        return {"id":identifier,"name":name,"group":group}

    @app.get('/api/knowledge/categories/{category_id}/deletion-preview')
    async def category_deletion_preview(category_id:str,request:Request):
        user=signed_in(request,('procurement',))
        preview,_=request.app.state.store.category_deletion_snapshot(user['org'],category_id)
        return preview

    @app.delete('/api/knowledge/categories/{category_id}')
    async def delete_knowledge_category(category_id:str,payload:DeleteKnowledgeCategory,request:Request):
        user=signed_in(request,('procurement',))
        return request.app.state.store.remove_knowledge_category(user,category_id,payload.revision)

    @app.post("/api/knowledge/uploads", status_code=201)
    async def create_upload(payload: UploadSession, request: Request):
        user = signed_in(request, ("procurement",))
        return await request.app.state.uploads.create(user, payload.model_dump())

    @app.get("/api/knowledge/uploads/{identifier}")
    async def get_upload(identifier: str, request: Request):
        user = signed_in(request, ("procurement",))
        return request.app.state.uploads.view(request.app.state.uploads.owned(user, identifier))

    @app.put("/api/knowledge/uploads/{identifier}/parts/{number}")
    async def upload_part(identifier: str, number: int, request: Request):
        user = signed_in(request, ("procurement",))
        return await request.app.state.uploads.put_part(user, identifier, number, request)

    @app.post("/api/knowledge/uploads/{identifier}/complete", status_code=202)
    async def complete_upload(identifier: str, request: Request):
        user = signed_in(request, ("procurement",))
        return await request.app.state.uploads.complete(user, identifier)

    @app.delete("/api/knowledge/uploads/{identifier}")
    async def cancel_upload(identifier: str, payload:DeleteConfirmation, request: Request):
        user = signed_in(request, ("procurement",))
        return await request.app.state.uploads.cancel(user, identifier)

    @app.post("/api/knowledge/import-file",status_code=201)
    @app.post("/api/knowledge/import-markdown",status_code=201)
    async def upload_markdown(request:Request,file:UploadFile=File(...),category_id:str|None=Form(None),
                              category_name:str|None=Form(None),group_name:str|None=Form(None),split_method:str=Form("current")):
        user=signed_in(request,("procurement",))
        filename=clean_filename(file.filename)
        legacy=request.url.path.endswith("import-markdown")
        started=time.perf_counter()
        def rejected(code,status):
            event(log,"kb.upload",logging.WARNING,account=user["id"],org=user["org"],filename=filename,
                  category=category_id or category_name,status="rejected",code=code,http_status=status,
                  elapsed_ms=round((time.perf_counter()-started)*1000))
        if extension_of(filename) not in ({"md"} if legacy else EXTENSIONS):
            rejected("INVALID_FILE_TYPE",400)
            raise Issue(400,"仅支持上传 .md 格式文件。" if legacy else "支持 DOCX、PDF、MD、TXT、XLSX、CSV、PPTX 文件。","INVALID_FILE_TYPE")
        if split_method not in ("current","paragraph","heading"):
            raise Issue(400,"请选择有效的切分方式。","INVALID_SPLIT_METHOD")
        try:
            content=await file.read(MAX_UPLOAD_BYTES+1)
        finally:
            await file.close()
        if len(content)>MAX_UPLOAD_BYTES:
            rejected("PAYLOAD_TOO_LARGE",413)
            raise Issue(413,"文件不能超过 100 MB。","PAYLOAD_TOO_LARGE")
        try:
            arguments=dict(filename=filename,category_id=category_id,category_name=category_name,
                           group_name=group_name,split_method=split_method)
            if legacy:
                try:
                    raw=content.decode("utf-8-sig")
                except UnicodeDecodeError as error:
                    raise Issue(400,"Markdown 文件须使用 UTF-8 编码。","INVALID_ENCODING") from error
                result=await import_markdown(request.app.state.store,request.app.state.core.models,user["org"],raw=raw,**arguments)
            else:
                result=await import_document(request.app.state.store,request.app.state.core.models,user["org"],content=content,**arguments)
        except ModelIssue as error:
            if error.code == "QDRANT_UNAVAILABLE":
                rejected(error.code,503)
                raise Issue(503,str(error),error.code) from error
            rejected("EMBED_UNAVAILABLE",503)
            raise Issue(503,f"本地 BGE 索引暂不可用：{error}","EMBED_UNAVAILABLE") from error
        except Issue as error:
            rejected(error.code,error.status)
            raise
        request.app.state.store.audit(user,"knowledge.markdown_uploaded" if legacy else "knowledge.file_uploaded",filename,
                                      {"collection":result["category"]["id"],"status":result["status"],
                                       "documents":result["documents_inserted"],"vectors":result["vectors"],"split_method":split_method,
                                       "ocr_pages":result.get("ocr_pages",0)})
        event(log,"kb.upload",account=user["id"],org=user["org"],filename=filename,bytes=len(content),
              category=result["category"]["id"],category_name=result["category"]["name"],
              status=result["status"],suppliers=result["suppliers"],
              documents_inserted=result["documents_inserted"],vectors=result["vectors"],
              ocr_pages=result.get("ocr_pages",0),
              elapsed_ms=round((time.perf_counter()-started)*1000))
        return result

    @app.post("/api/knowledge")
    async def create_doc(payload:SaveKnowledge,request:Request):
        return await save_doc(payload,request)

    @app.put("/api/knowledge/{doc_id}")
    async def update_doc(doc_id:str,payload:SaveKnowledge,request:Request):
        return await save_doc(payload,request,doc_id)

    async def save_doc(payload,request,doc_id=None):
        user=signed_in(request,("procurement",))
        store=request.app.state.store
        verification_reset=[]
        with store.transaction():
            active, revision=1,1
            if doc_id:
                current=current_doc(store,user,doc_id)
                if payload.rev != current["rev"]:
                    raise Issue(409,"资料版本已变化，请刷新后再编辑。","VERSION_CONFLICT")
                if payload.kind!=store.read(current["data"])["kind"]:
                    raise Issue(400,"现有资料的类别不可变更。")
                active, revision=current["active"],current["rev"]+1
            else:
                doc_id="KB-"+uuid4().hex[:12].upper()
            body=payload.model_dump(mode="json",exclude={"rev"})
            collection=body.get('collection')
            implicit='general' if payload.kind in ('policy','risk') else 'other'
            if (collection and not store.knowledge_category(user['org'],collection)) or (not collection and store.one(
                    'SELECT 1 FROM knowledge_category_removals WHERE org=? AND id=?',user['org'],implicit)):
                raise Issue(400,'所选知识库分类已删除或不可用，请选择有效分类。','CATEGORY_NOT_FOUND')
            if payload.kind in ("supplier", "price"):
                store.validate_supplier_name(body["metadata"], store.supplier_names(user["org"]))
            if payload.kind == "supplier":
                previous = store.read(current["data"])["metadata"] if revision > 1 else {}
                meta = body["metadata"]
                same_supplier = all(meta[key] == previous.get(key) for key in ("entity_id", "name"))
                meta["background_snapshot"] = previous.get("background_snapshot") if same_supplier else None
                if revision>1:
                    old=store.read(current["data"])
                    old_evidence=previous.get("scoring_evidence") or {}
                    evidence=meta["scoring_evidence"]
                    changed_source=any(body.get(key)!=old.get(key) for key in ("body","source","date"))
                    checks={"identity":("entity_id","name","registry","operation","qualification","qualification_until"),
                            "supply_service":("available_qty","availability_unit","lead_time_days","warranty_months","service_terms","region"),
                            "finance_payment":("financial_status","payment_terms")}
                    for group,keys in checks.items():
                        changed=changed_source or any(meta.get(key)!=previous.get(key) for key in keys)
                        if changed and evidence.get(group) and evidence[group]==old_evidence.get(group):
                            evidence[group]=None
                            verification_reset.append(group)
            if body["collection"] is None and doc_id and revision > 1:
                body["collection"] = store.doc(user["org"], current)["collection"]
            if body["collection"] and not store.knowledge_category(user["org"],body["collection"]):
                raise Issue(400,"请选择本组织的知识库分类。","CATEGORY_NOT_FOUND")
            body["updated"]=now()
            store.execute("INSERT INTO knowledge VALUES(?,?,?,?,?)",user["org"],doc_id,revision,active,store.seal(body))
            store.audit(user,"knowledge.saved",doc_id,{"rev":revision})
        return {"id":doc_id,"rev":revision,"verification_reset":verification_reset}

    @app.post("/api/knowledge/{doc_id}/state")
    async def doc_state(doc_id:str,payload:Revision,request:Request):
        user=signed_in(request,("procurement",))
        store=request.app.state.store
        with store.transaction():
            current=current_doc(store,user,doc_id)
            if payload.rev != current["rev"]:
                raise Issue(409,"资料版本已变化，请刷新。","VERSION_CONFLICT")
            if bool(current["active"]) != payload.active:
                data=store.read(current["data"])
                data["updated"]=now()
                store.execute("INSERT INTO knowledge VALUES(?,?,?,?,?)",user["org"],doc_id,current["rev"]+1,int(payload.active),store.seal(data))
                store.audit(user,"knowledge.enabled" if payload.active else "knowledge.archived",doc_id,{"rev":current["rev"]+1})
        return {"ok":True}

    @app.delete("/api/knowledge/{doc_id}")
    async def remove_doc(doc_id:str,rev:int,payload:DeleteConfirmation,request:Request):
        user=signed_in(request,("procurement",))
        store=request.app.state.store
        with store.transaction():
            current=current_doc(store,user,doc_id)
            if rev != current["rev"]:
                raise Issue(409,"资料版本已变化，请刷新。","VERSION_CONFLICT")
            store.execute("INSERT INTO knowledge_removals VALUES(?,?,?)",user["org"],doc_id,now())
            store.audit(user,"knowledge.deleted",doc_id,{"rev":rev})
        return {"ok":True}

    @app.get("/api/runtime-logs")
    async def runtime_logs(request:Request,level:str="all",domain:str="all",q:str="",trace:str="",
                           limit:int=400):
        """Process wide runtime log tail. Administrators only, read only, no org filter."""
        signed_in(request,("admin",))
        if level.upper() not in ("ALL","DEBUG","INFO","WARNING","ERROR","CRITICAL"):
            raise Issue(400,"不支持的日志级别。","INVALID_INPUT")
        if domain.lower() not in ("all",)+DOMAINS:
            raise Issue(400,"不支持的事件域。","INVALID_INPUT")
        if trace and not TRACE_ID.fullmatch(trace):
            raise Issue(400,"trace_id 格式不正确。","INVALID_INPUT")
        return read_logs(level=level,domain=domain,query=q[:200],trace=trace,
                         limit=max(1,min(limit,MAX_LIMIT)))

    @app.get("/api/operations")
    async def operations(request:Request):
        user=signed_in(request,("admin",))
        store=request.app.state.store
        rows=store.many("SELECT state,count(*) AS count FROM tasks WHERE org=? GROUP BY state",user["org"])
        recent=store.many("SELECT at,actor,action,target FROM audit WHERE org=? ORDER BY seq DESC LIMIT 50",user["org"])
        runs=store.many("SELECT r.state,r.data FROM runs r JOIN tasks t ON r.task=t.id WHERE t.org=? ORDER BY r.updated DESC LIMIT 200",user["org"])
        durations,failures,clarification,usage=[],{},0,0
        end_to_end=[]
        source_errors=0
        provider_usage={}
        for row in runs:
            data=store.read(row["data"])
            nodes=data["nodes"].values()
            for node in nodes:
                tokens=node.get("usage",{}).get("total_tokens",0)
                usage+=tokens
                bucket=provider_usage.setdefault(node["model"],{"input":0,"cache_hit":0,"cache_miss":0,"output":0})
                for key,metric in (("input","prompt_tokens"),("cache_hit","prompt_cache_hit_tokens"),
                                   ("cache_miss","prompt_cache_miss_tokens"),("output","completion_tokens")):
                    bucket[key]+=node.get("usage",{}).get(metric,0)
                lookups=node["data"].get("sources",[])
                if isinstance(lookups,list):
                    source_errors+=sum(source["state"]=="unavailable" for source in lookups)
            clarification+=data["clarification_seconds"]
            if data["review_ready"]:
                durations.append(sum(n["elapsed_ms"] for n in nodes))
                elapsed=(datetime.fromisoformat(data["review_ready"])-datetime.fromisoformat(data["received_at"])).total_seconds()
                end_to_end.append(round(max(0,elapsed-data["clarification_seconds"])*1000))
            for error in data["errors"]:
                failures[error["code"]]=failures.get(error["code"],0)+1
        accepts=[store.read(r["data"]).get("accepted_ms") for r in store.many(
            "SELECT data FROM audit WHERE org=? AND action='task.submitted' ORDER BY seq DESC LIMIT 200",user["org"]) if r["data"]]
        def percentile(values, rate):
            numbers=sorted(n for n in values if n is not None)
            return numbers[math.ceil(len(numbers)*rate)-1] if numbers else None
        return {"states":rows,"events":recent,"runs":len(runs),"complete":len(durations),"failures":failures,"token_usage":usage,
                "model_usage":provider_usage,"source_errors":source_errors,"clarification_seconds":clarification,
                "analysis_ms_median":percentile(durations,.5),"review_ready_p95":percentile(end_to_end,.95),
                "acceptance_p95":percentile(accepts,.95),
                "models":{"chat":core(request).models.model,"embedding":core(request).models.embed_name,
                          "configured":bool(core(request).models.key)}}

    return app


app=make_app(autostart_monitor=True)


def run():
    import uvicorn

    configure_logging()
    host=os.getenv("HOST","127.0.0.1")
    cert,key=os.getenv("TLS_CERT_PATH"),os.getenv("TLS_KEY_PATH")
    if bool(cert) != bool(key):
        raise SystemExit("Configure both TLS_CERT_PATH and TLS_KEY_PATH.")
    if host not in ("127.0.0.1","localhost","::1") and not cert:
        raise SystemExit("TLS is required when binding to a non-loopback interface.")
    uvicorn.run(app,host=host,port=int(os.getenv("PORT","8000")),ssl_certfile=cert,ssl_keyfile=key,
                access_log=True,log_config=None)


if __name__=="__main__":
    run()
