"""Durable, owner-scoped resumable uploads; one bounded import worker per app.

The service runs in a single uvicorn process. Each completed part is fsynced before
its checksum is committed to an encrypted manifest. Restarting resumes queued
imports and preserves receiving sessions; unfinished parts must be sent again.
"""
import asyncio
from hashlib import sha256
import logging
import os
import re
import shutil
import time
from uuid import uuid4

from backend.infrastructure.database import Issue
from backend.infrastructure.model_services import ModelIssue
from backend.logging_setup import event
from backend.services.document_upload import (
    EXTENSIONS, MAX_PDF_BYTES, MAX_UPLOAD_BYTES, clean_filename, extension_of, import_document,
)
from backend.services.markdown_knowledge import resolve_category


CHUNK_BYTES = 8 * 1024 * 1024
RETENTION_SECONDS = 24 * 60 * 60
log = logging.getLogger("procurement.knowledge")


class UploadJobs:
    def __init__(self, store, models):
        self.store, self.models = store, models
        self.root = store.path / "upload-jobs"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.jobs, self.locks = {}, {}
        self.queue = asyncio.Queue()
        for directory in self.root.iterdir():
            if not directory.is_dir() or not re.fullmatch(r"[a-f0-9]{32}", directory.name):
                continue
            try:
                job = store.read((directory / "manifest").read_bytes())
                if job["id"] != directory.name:
                    continue
                self.jobs[job["id"]] = job
                if job["state"] in ("queued", "processing"):
                    job.update(state="queued", stage="queued")
                    self.save(job)
                    self.queue.put_nowait(job["id"])
            except Exception:
                log.exception("上传任务恢复失败 %s", directory.name)
        self.cleanup()

    def directory(self, job):
        return self.root / job["id"]

    def source(self, job):
        return self.directory(job) / "source.bin"

    def save(self, job):
        directory = self.directory(job)
        temporary = directory / "manifest.tmp"
        with temporary.open("wb") as target:
            target.write(self.store.seal(job))
            target.flush()
            os.fsync(target.fileno())
        temporary.replace(directory / "manifest")

    def lock(self, key):
        return self.locks.setdefault(key, asyncio.Lock())

    def cleanup(self):
        cutoff = time.time() - RETENTION_SECONDS
        for identifier, job in list(self.jobs.items()):
            if job["updated"] < cutoff and job["state"] not in ("processing", "queued"):
                try:
                    shutil.rmtree(self.directory(job))
                except OSError:
                    log.warning("上传临时文件清理失败 %s", identifier)
                    continue
                del self.jobs[identifier]
                for key in list(self.locks):
                    if key.startswith(identifier):
                        del self.locks[key]

    def owned(self, user, identifier):
        job = self.jobs.get(identifier)
        if not job or job["org"] != user["org"] or job["account"] != user["id"]:
            raise Issue(404, "找不到上传任务，请重新选择文件。", "UPLOAD_NOT_FOUND")
        if job["updated"] < time.time() - RETENTION_SECONDS and job["state"] not in ("processing", "queued"):
            raise Issue(410, "上传记录已过期，请重新选择文件上传。", "UPLOAD_EXPIRED")
        return job

    @staticmethod
    def view(job):
        return {key: job[key] for key in (
            "id", "filename", "size", "chunk_size", "parts", "state", "stage", "completed_pages", "total_pages",
            "result", "error",
        )}

    async def create(self, user, payload):
        self.cleanup()
        filename = clean_filename(payload["filename"])
        extension = extension_of(filename)
        if extension not in EXTENSIONS:
            raise Issue(400, "不支持此文件格式。", "INVALID_FILE_TYPE")
        limit = MAX_PDF_BYTES if extension == "pdf" else MAX_UPLOAD_BYTES
        if not 0 < payload["size"] <= limit:
            raise Issue(413, f"{extension.upper()} 文件须大于 0 且不超过 {limit // 1024 // 1024} MiB。", "PAYLOAD_TOO_LARGE")
        if payload["split_method"] not in ("current", "paragraph", "heading"):
            raise Issue(400, "请选择有效的切分方式。", "INVALID_SPLIT_METHOD")
        fields = {key: payload.get(key) for key in ("category_id", "category_name", "group_name")}
        resolve_category(self.store, user["org"], **fields)
        active = [job for job in self.jobs.values() if job["state"] in ("receiving", "queued", "processing")]
        if len(active) >= 32 or sum(job["account"] == user["id"] and job["org"] == user["org"] for job in active) >= 4:
            raise Issue(429, "待处理上传任务过多，请完成或取消已有任务后重试。", "UPLOAD_BUSY")
        job = dict(id=uuid4().hex, account=user["id"], org=user["org"], filename=filename,
                   size=payload["size"], chunk_size=CHUNK_BYTES, parts={}, state="receiving", stage="receiving",
                   completed_pages=0, total_pages=0, updated=time.time(), result=None, error=None,
                   arguments={**fields, "split_method": payload["split_method"]})
        self.directory(job).mkdir(mode=0o700)
        try:
            with self.source(job).open("wb") as target:
                target.truncate(job["size"])
            self.save(job)
        except OSError:
            shutil.rmtree(self.directory(job), ignore_errors=True)
            raise Issue(503, "上传临时空间不可用，请检查磁盘空间后重试。", "UPLOAD_STORAGE_UNAVAILABLE")
        self.jobs[job["id"]] = job
        return self.view(job)

    async def put_part(self, user, identifier, number, request):
        job = self.owned(user, identifier)
        count = (job["size"] + CHUNK_BYTES - 1) // CHUNK_BYTES
        if not 0 <= number < count:
            raise Issue(400, "分片编号无效。", "INVALID_PART")
        async with self.lock(identifier + ":" + str(number)):
            if job["state"] != "receiving":
                raise Issue(409, "文件已提交处理，无需继续上传。", "UPLOAD_SUBMITTED")
            expected = min(CHUNK_BYTES, job["size"] - number * CHUNK_BYTES)
            previous = job["parts"].get(str(number))
            received, checksum = 0, sha256()
            target = None if previous else self.source(job).open("r+b")
            try:
                if target:
                    target.seek(number * CHUNK_BYTES)
                async for block in request.stream():
                    received += len(block)
                    if received > expected:
                        raise Issue(413, "分片大小超过限制。", "PAYLOAD_TOO_LARGE")
                    checksum.update(block)
                    if target:
                        await asyncio.to_thread(target.write, block)
                if received != expected:
                    raise Issue(400, "分片不完整，请重试此分片。", "INCOMPLETE_PART")
                digest = checksum.hexdigest()
                if previous and previous != digest:
                    raise Issue(409, "文件内容与已上传分片不同，请移除文件后重新上传。", "PART_CONFLICT")
                if target:
                    await asyncio.to_thread(target.flush)
                    await asyncio.to_thread(os.fsync, target.fileno())
                async with self.lock(identifier):
                    if job["state"] != "receiving":
                        raise Issue(409, "上传已取消或提交。", "UPLOAD_SUBMITTED")
                    job["parts"][str(number)] = digest
                    job["updated"] = time.time()
                    self.save(job)
                return {"part": number, "sha256": digest}
            finally:
                if target:
                    target.close()

    async def complete(self, user, identifier):
        job = self.owned(user, identifier)
        async with self.lock(identifier):
            if job["state"] == "cancelled":
                raise Issue(409, "上传已取消，请重新选择文件。", "UPLOAD_CANCELLED")
            if job["state"] in ("receiving", "failed"):
                count = (job["size"] + CHUNK_BYTES - 1) // CHUNK_BYTES
                if len(job["parts"]) != count:
                    raise Issue(409, "文件尚未上传完整，请继续上传缺少的分片。", "INCOMPLETE_UPLOAD")
                if not self.source(job).is_file():
                    raise Issue(410, "源文件已过期，请重新上传。", "UPLOAD_EXPIRED")
                job.update(state="queued", stage="queued", updated=time.time(), error=None)
                self.save(job)
                self.queue.put_nowait(identifier)
        return self.view(job)

    async def cancel(self, user, identifier):
        job = self.owned(user, identifier)
        async with self.lock(identifier):
            if job["state"] in ("processing", "queued"):
                raise Issue(409, "文件已进入后台处理，请等待完成。", "UPLOAD_SUBMITTED")
            # Keep a tombstone until expiry so a late request cannot reopen it.
            job.update(state="cancelled", stage="cancelled", updated=time.time())
            self.save(job)
            # A receiving request may still hold the file open on Windows. Its
            # state check below prevents submission; cleanup retries on expiry.
            try:
                self.source(job).unlink(missing_ok=True)
            except PermissionError:
                pass
        return {"state": "cancelled"}

    async def worker(self):
        while True:
            try:
                identifier = await asyncio.wait_for(self.queue.get(), timeout=60)
            except TimeoutError:
                self.cleanup()
                continue
            job = self.jobs[identifier]
            try:
                await self.process(job)
            except asyncio.CancelledError:
                job.update(state="queued", stage="queued", updated=time.time())
                self.save(job)
                raise
            except Exception:
                log.exception("上传后台任务失败 %s", identifier)
                job.update(state="failed", stage="failed", error={"code": "IMPORT_FAILED", "message": "文件处理失败，请重试。"})
                self.save(job)
            finally:
                self.queue.task_done()

    async def process(self, job):
        job.update(state="processing", stage="extracting", completed_pages=0, total_pages=0, updated=time.time(), error=None)
        self.save(job)
        loop = asyncio.get_running_loop()

        def update(stage, completed, total):
            if job["state"] == "processing":
                job["stage"] = stage
                if stage != "indexing":
                    job.update(completed_pages=completed, total_pages=total)

        def progress(stage, completed, total):
            loop.call_soon_threadsafe(update, stage, completed, total)

        started = time.perf_counter()
        try:
            account = self.store.one("SELECT id,org,role,active FROM accounts WHERE id=?", job["account"])
            if not account or not account["active"] or account["org"] != job["org"] or account["role"] != "procurement":
                raise Issue(403, "上传账号权限已变更，请联系管理员。", "FORBIDDEN")
            result = await import_document(self.store, self.models, job["org"], filename=job["filename"],
                                           content=self.source(job), progress=progress, **job["arguments"])
            self.store.audit(account, "knowledge.file_uploaded", job["filename"],
                             {"upload_id": job["id"], "documents": result["documents_inserted"], "vectors": result["vectors"]})
            job.update(state="completed", stage="completed", result=result)
            try:
                self.source(job).unlink(missing_ok=True)
            except OSError:
                log.warning("完成后的上传源文件将在过期时重试清理 %s", job["id"])
        except (Issue, ModelIssue) as error:
            job.update(state="failed", stage="failed", error={"code": error.code, "message": str(error)})
        finally:
            job["updated"] = time.time()
            self.save(job)
            event(log, "kb.upload_job", account=job["account"], org=job["org"], upload_id=job["id"],
                  status=job["state"], bytes=job["size"], elapsed_ms=round((time.perf_counter() - started) * 1000))
