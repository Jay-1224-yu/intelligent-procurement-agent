import os
import unittest
from unittest import mock
from uuid import uuid4

from backend.infrastructure.model_services import lookup
from backend.infrastructure.qdrant_vectors import QdrantIssue
from scripts.migrate_qdrant import migrate
from tests import test_workbench as fixtures
from tests import test_document_upload as uploads
from tests import test_mysql as mysql


class QdrantFixture:
    def setUp(self):
        prefix = "procurement_test_"+uuid4().hex
        environment = mock.patch.dict(os.environ, {"QDRANT_COLLECTION_PREFIX": prefix})
        environment.start()
        self.addCleanup(environment.stop)
        super().setUp()
        self.client.app.state.store.vector_backend = "qdrant"
        self.client.app.state.core.models.vectors.prefix = prefix
        self.addCleanup(self.clean_vectors)

    def clean_vectors(self):
        async def clean():
            vectors = self.client.app.state.core.models.vectors
            result = await vectors.request("GET", "/collections")
            for collection in result["collections"]:
                if collection["name"].startswith(vectors.prefix+"_"):
                    await vectors.request("DELETE", "/collections/"+collection["name"])
        self.client.portal.call(clean)


@unittest.skipUnless(os.getenv("TEST_QDRANT") == "1", "Set TEST_QDRANT=1 for local Qdrant integration tests")
class QdrantWorkbenchTests(QdrantFixture, fixtures.WorkbenchTests):
    def test_exact_parity_migration_and_isolation(self):
        self.seed()
        store = self.client.app.state.store
        models = self.client.app.state.core.models
        query = {"text": "办公椅", "name": "办公椅", "category": "办公用品", "suppliers": [], "quantity": 100, "unit": "把"}
        async def compare():
            refs = [{"id": doc["id"], "rev": doc["rev"]} for doc in store.docs("org1")]
            for kind in ("price", "supplier", "risk", "policy"):
                store.vector_backend = "mysql"
                expected = await lookup(store, models, "org1", refs, kind, [query])
                store.vector_backend = "qdrant"
                actual = await lookup(store, models, "org1", refs, kind, [query])
                self.assertEqual(actual, expected)
            report = await migrate(store, models.vectors)
            self.assertEqual(await migrate(store, models.vectors, verify_only=True), report)
            self.assertEqual(await migrate(store, models.vectors), report)
            self.assertGreater(report["chunks"], 0)
            foreign = await lookup(store, models, "org2", refs, "price", [query])
            self.assertEqual(foreign["status"], "no_hits")
            with mock.patch.object(models.vectors, "best_chunks", side_effect=QdrantIssue("offline")):
                failed = await lookup(store, models, "org1", refs, "price", [query])
                self.assertEqual(failed["error"], "QDRANT_UNAVAILABLE")
        self.client.portal.call(compare)


@unittest.skipUnless(os.getenv("TEST_QDRANT") == "1", "Set TEST_QDRANT=1 for local Qdrant integration tests")
class QdrantUploadTests(QdrantFixture, uploads.DocumentUploadTests):
    @unittest.skipUnless(os.getenv("TEST_REAL_BGE") == "1", "Set TEST_REAL_BGE=1 for real local BGE upload")
    def test_real_bge_formats(self):
        for extension, (content, expected) in uploads.format_files().items():
            with self.subTest(extension=extension):
                response = self.upload("real."+extension, content)
                self.assertEqual(response.status_code, 201, response.text)
        async def verify():
            store = self.client.app.state.store
            models = self.client.app.state.core.models
            rows = store.many("SELECT model,data FROM vectors")
            self.assertTrue(rows)
            for row in rows:
                self.assertTrue(row["model"].startswith("bge-m3:latest@"))
                self.assertTrue(all(len(part[2]) == 1024 for part in store.read(row["data"])))
            report = await migrate(store, models.vectors, verify_only=True)
            self.assertGreaterEqual(report["records"], 7)
        self.client.portal.call(verify)

    def test_qdrant_failure_rolls_back_upload(self):
        store = self.client.app.state.store
        models = self.client.app.state.core.models
        before = self.client.portal.call(lambda: store.one("SELECT count(*) AS n FROM knowledge")["n"])
        with mock.patch.object(models.vectors, "ensure_document", side_effect=QdrantIssue("offline")):
            response = self.upload("rollback.txt", b"procurement document", category_name="rollback")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "QDRANT_UNAVAILABLE")
        self.assertEqual(self.client.portal.call(lambda: store.one("SELECT count(*) AS n FROM knowledge")["n"]), before)


@unittest.skipUnless(os.getenv("TEST_QDRANT") == "1" and os.getenv("TEST_MYSQL") == "1", "Set TEST_QDRANT=1 and TEST_MYSQL=1")
class QdrantMySQLTests(QdrantFixture, mysql.MySQLWorkbenchTests):
    test_exact_parity_migration_and_isolation = QdrantWorkbenchTests.test_exact_parity_migration_and_isolation
