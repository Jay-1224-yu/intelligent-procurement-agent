import asyncio
from hashlib import sha256
import time
import unittest
from pathlib import Path
from unittest import mock

from backend.services.document_upload import MAX_PDF_BYTES, MAX_UPLOAD_BYTES
from backend.services.upload_jobs import CHUNK_BYTES, RETENTION_SECONDS, UploadJobs
from tests import test_workbench as fixtures
from tests.test_document_upload import pdf_file


class UploadJobTests(unittest.TestCase):
    setUp = fixtures.WorkbenchTests.setUp
    call = fixtures.WorkbenchTests.call
    good = fixtures.WorkbenchTests.good
    parsed = fixtures.WorkbenchTests.parsed
    dash = fixtures.WorkbenchTests.dash

    def create(self, name="资料.pdf", size=None, **fields):
        return self.client.post("/api/knowledge/uploads", headers=self.headers["proc"], json={
            "filename": name, "size": size if size is not None else len(pdf_file()),
            "category_name": "大文件资料", **fields,
        })

    def part(self, job, number, content, account="proc"):
        return self.client.put(f'/api/knowledge/uploads/{job["id"]}/parts/{number}',
                               headers={**self.headers[account], "Content-Type": "application/octet-stream"}, content=content)

    def complete(self, job):
        return self.call("proc", "POST", f'/api/knowledge/uploads/{job["id"]}/complete', {})

    def wait(self, job):
        async def drain():
            await asyncio.wait_for(self.client.app.state.uploads.queue.join(), timeout=20)
        self.client.portal.call(drain)
        return self.parsed("proc", "GET", "/api/knowledge/uploads/"+job["id"])

    def test_background_import_and_idempotent_complete(self):
        content = pdf_file()
        job = self.create(split_method="paragraph").json()
        self.assertEqual(job["chunk_size"], CHUNK_BYTES)
        self.assertEqual(self.complete(job).status_code, 409)
        response = self.part(job, 0, content)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["sha256"], sha256(content).hexdigest())
        self.assertEqual(self.complete(job).status_code, 202)
        done = self.wait(job)
        self.assertEqual(done["state"], "completed", done)
        self.assertGreater(done["result"]["vectors"], 0)
        self.assertEqual(done["result"]["split_method"], "paragraph")
        self.assertEqual(self.complete(job).json()["state"], "completed")
        self.assertEqual(len(self.dash("proc")["kb"]), 1)
        source = self.client.app.state.uploads.root / job["id"] / "source.bin"
        self.assertFalse(source.exists())

    def test_size_types_and_category_validation(self):
        self.assertEqual(self.create(size=MAX_PDF_BYTES).status_code, 201)
        self.assertEqual(self.create(size=MAX_PDF_BYTES+1).status_code, 413)
        self.assertEqual(self.create(name="资料.txt", size=MAX_UPLOAD_BYTES+1).status_code, 413)
        self.assertEqual(self.create(size=0).status_code, 422)
        self.assertEqual(self.create(size="200").status_code, 422)
        self.assertEqual(self.create(name="bad.exe").status_code, 400)
        self.assertEqual(self.create(category_id="missing").status_code, 400)
        self.assertEqual(self.create(split_method="bad").status_code, 400)

    def test_parts_are_bounded_and_duplicates_do_not_corrupt(self):
        content = b"original"
        job = self.create(name="资料.txt", size=len(content)).json()
        self.assertEqual(self.part(job, -1, content).status_code, 400)
        self.assertEqual(self.part(job, 1, content).status_code, 400)
        self.assertEqual(self.part(job, 0, b"short").status_code, 400)
        self.assertEqual(self.part(job, 0, content+b"x").status_code, 413)
        self.assertEqual(self.part(job, 0, content).status_code, 200)
        self.assertEqual(self.part(job, 0, content).status_code, 200)
        self.assertEqual(self.part(job, 0, b"modified").status_code, 409)
        self.assertEqual(self.complete(job).status_code, 202)
        self.assertEqual(self.wait(job)["state"], "completed")
        self.assertEqual(self.dash("proc")["kb"][0]["body"], "original")

    def test_out_of_order_parts_resume_and_encrypted_manifest(self):
        content = b"text" + b"\0" * (CHUNK_BYTES-4) + b"second part"
        job = self.create(name="资料.txt", size=len(content)).json()
        self.assertEqual(self.part(job, 1, content[CHUNK_BYTES:]).status_code, 200)
        self.assertEqual(self.complete(job).status_code, 409)

        async def recover():
            original = self.client.app.state.uploads
            restored = UploadJobs(original.store, original.models)
            recovered = restored.owned({"id": "proc", "org": "org1"}, job["id"])
            self.assertEqual(recovered["parts"], {"1": sha256(content[CHUNK_BYTES:]).hexdigest()})
            self.assertNotIn(b'"account"', (restored.root/job["id"]/"manifest").read_bytes())
        self.client.portal.call(recover)
        self.assertEqual(self.part(job, 0, content[:CHUNK_BYTES]).status_code, 200)
        self.assertEqual(self.complete(job).status_code, 202)
        self.assertEqual(self.wait(job)["state"], "completed")

    def test_ownership_and_role_are_enforced(self):
        job = self.create().json()
        for account in ("buyer", "outside"):
            self.assertEqual(self.part(job, 0, pdf_file(), account).status_code, 403)

        async def inspect_other():
            with self.assertRaises(Exception) as raised:
                self.client.app.state.uploads.owned({"id":"another-proc", "org":"org1"}, job["id"])
            self.assertEqual(raised.exception.status, 404)
            with self.assertRaises(Exception) as raised:
                self.client.app.state.uploads.owned({"id":"proc", "org":"other-org"}, job["id"])
            self.assertEqual(raised.exception.status, 404)
        self.client.portal.call(inspect_other)
        self.assertEqual(self.client.get("/api/knowledge/uploads/"+job["id"]).status_code, 401)

    def test_failed_index_can_retry_without_reupload(self):
        job = self.create().json()
        self.part(job, 0, pdf_file()).raise_for_status()
        self.client.app.state.core.models.embed_failure = True
        self.complete(job).raise_for_status()
        failed = self.wait(job)
        self.assertEqual(failed["state"], "failed", failed)
        self.assertEqual(self.dash("proc")["kb"], [])
        self.client.app.state.core.models.embed_failure = False
        self.complete(job).raise_for_status()
        self.assertEqual(self.wait(job)["state"], "completed")

    def test_cancel_expiry_and_active_limit(self):
        job = self.create().json()
        for body in (None,{}, {'confirmed':False}):
            self.assertEqual(self.call("proc","DELETE","/api/knowledge/uploads/"+job["id"],body).status_code,422)
        self.good("proc", "DELETE", "/api/knowledge/uploads/"+job["id"], {'confirmed':True})
        self.assertEqual(self.part(job, 0, pdf_file()).status_code, 409)
        self.assertEqual(self.complete(job).status_code, 409)
        for _ in range(4):
            self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.create().status_code, 429)

        async def expire():
            manager = self.client.app.state.uploads
            for item in manager.jobs.values():
                item["updated"] = time.time()-RETENTION_SECONDS-1
            manager.cleanup()
            self.assertEqual(manager.jobs, {})
        self.client.portal.call(expire)
        self.assertEqual(self.create().status_code, 201)

    def test_restart_requeues_processing_and_queued_jobs(self):
        job = self.create().json()
        self.part(job, 0, pdf_file()).raise_for_status()

        async def recover():
            manager = self.client.app.state.uploads
            item = manager.jobs[job["id"]]
            item.update(state="processing", stage="ocr")
            manager.save(item)
            restored = UploadJobs(manager.store, manager.models)
            self.assertEqual(restored.jobs[job["id"]]["state"], "queued")
            self.assertEqual(restored.queue.get_nowait(), job["id"])
            item.update(state="receiving", stage="receiving")
            manager.save(item)
        self.client.portal.call(recover)

    def test_progress_updates_from_extraction(self):
        job = self.create().json()
        self.part(job, 0, pdf_file()).raise_for_status()
        self.complete(job).raise_for_status()
        done = self.wait(job)
        self.assertEqual(done["total_pages"], 1)
        self.assertEqual(done["completed_pages"], 1)

    def test_cleanup_failure_does_not_turn_committed_import_into_failure(self):
        job = self.create().json()
        self.part(job, 0, pdf_file()).raise_for_status()
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("file held open")):
            self.complete(job).raise_for_status()
            self.assertEqual(self.wait(job)["state"], "completed")
        self.assertEqual(len(self.dash("proc")["kb"]), 1)

    def test_storage_failure_removes_untracked_source(self):
        manager = self.client.app.state.uploads
        with mock.patch.object(manager, "save", side_effect=OSError("disk full")):
            response = self.create()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "UPLOAD_STORAGE_UNAVAILABLE")
        self.assertEqual(list(manager.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
