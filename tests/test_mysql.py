"""Run the workbench contract tests against isolated local MySQL databases."""

import os
import re
import sqlite3
from contextlib import closing
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import pymysql

from backend.infrastructure.database import Store
from backend.infrastructure.mysql_backend import mysql_options
from scripts.migrate_mysql import migrate
from tests import test_workbench as base
from tests import test_document_upload as uploads
from tests import test_pdf_ocr as ocr
from tests import test_category_deletion as categories


def mysql_store(path=None, **kwargs):
    return Store(path, backend="mysql")


@unittest.skipUnless(os.getenv("TEST_MYSQL")=="1", "Set TEST_MYSQL=1 for local MySQL integration tests")
class MySQLDocumentUploadTests(uploads.DocumentUploadTests):
    def setUp(self):
        self.mysql_database = "procurement_test_" + uuid.uuid4().hex[:12]
        environment = patch.dict(os.environ, {"MYSQL_DATABASE":self.mysql_database})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(self.drop_test_database)
        for target in ("tests.test_workbench.Store", "backend.api.server.Store"):
            replacement = patch(target,mysql_store)
            replacement.start()
            self.addCleanup(replacement.stop)
        super().setUp()

    def drop_test_database(self):
        MySQLWorkbenchTests.drop_test_database(self)


@unittest.skipUnless(os.getenv("TEST_MYSQL")=="1", "Set TEST_MYSQL=1 for local MySQL integration tests")
class MySQLPdfOcrUploadTests(ocr.PdfOcrUploadTests):
    def setUp(self):
        self.mysql_database = "procurement_test_" + uuid.uuid4().hex[:12]
        environment = patch.dict(os.environ, {"MYSQL_DATABASE":self.mysql_database})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(self.drop_test_database)
        for target in ("tests.test_workbench.Store", "backend.api.server.Store"):
            replacement = patch(target,mysql_store)
            replacement.start()
            self.addCleanup(replacement.stop)
        super().setUp()

    def drop_test_database(self):
        MySQLWorkbenchTests.drop_test_database(self)


@unittest.skipUnless(os.getenv("TEST_MYSQL")=="1", "Set TEST_MYSQL=1 for local MySQL integration tests")
class MySQLCategoryDeletionTests(categories.CategoryDeletionTests):
    def setUp(self):
        self.mysql_database = "procurement_test_" + uuid.uuid4().hex[:12]
        environment = patch.dict(os.environ, {"MYSQL_DATABASE":self.mysql_database})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(self.drop_test_database)
        for target in ("tests.test_workbench.Store", "backend.api.server.Store"):
            replacement = patch(target,mysql_store)
            replacement.start()
            self.addCleanup(replacement.stop)
        super().setUp()

    def drop_test_database(self):
        MySQLWorkbenchTests.drop_test_database(self)


@unittest.skipUnless(os.getenv("TEST_MYSQL")=="1", "Set TEST_MYSQL=1 for local MySQL integration tests")
class MySQLWorkbenchTests(base.WorkbenchTests):
    def setUp(self):
        self.mysql_database = "procurement_test_" + uuid.uuid4().hex[:12]
        environment = patch.dict(os.environ, {"MYSQL_DATABASE":self.mysql_database})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(self.drop_test_database)
        for target in ("tests.test_workbench.Store", "backend.api.server.Store"):
            replacement = patch(target,mysql_store)
            replacement.start()
            self.addCleanup(replacement.stop)
        super().setUp()

    def drop_test_database(self, database=None):
        database = database or self.mysql_database
        if not re.fullmatch(r"procurement_test_[0-9a-f]{12}",database):
            raise ValueError("Refusing to drop a database outside the test namespace")
        options = mysql_options()
        options.pop("database")
        with pymysql.connect(**options) as connection:
            with connection.cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS `{database}`")

    def test_idempotency_and_submission_transaction(self):
        self.route()
        task = self.submit()
        self.assertEqual(self.submit(),task)
        conflict = self.call("buyer","POST","/api/tasks",{"raw":base.SAMPLE+"增加订单","idempotency_key":"idempotency"})
        self.assertEqual(conflict.status_code,409)
        async def sql(statement):
            self.client.app.state.store.execute(statement)
        self.client.portal.call(sql,"CREATE TRIGGER reject_review BEFORE INSERT ON reviews FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='test'")
        self.node()
        row = self.dash("buyer")["tasks"][0]
        self.assertEqual((row["state"],row["step"],row["versions"]),("failed",5,[]))
        self.assertEqual(self.dash("review")["mail"],[])
        self.client.portal.call(sql,"DROP TRIGGER reject_review")
        self.assertEqual(self.action(task,"retry").status_code,200)
        self.node()
        self.assertEqual(len(self.dash("buyer")["tasks"][0]["versions"]),1)
        self.assertEqual(len(self.dash("review")["mail"]),1)
        self.assertEqual(len(self.client.app.state.core.models.calls),10)

    def test_mysql_backup_can_be_read_with_existing_key(self):
        self.route();self.seed()
        task = self.submit();self.node();self.approve(task)
        snapshot = Path(self.temp.name)/"backup.sqlite"
        async def backup():
            with closing(sqlite3.connect(snapshot)) as destination:
                self.client.app.state.store.backup(destination)
        self.client.portal.call(backup)
        with closing(sqlite3.connect(snapshot)) as saved:
            self.assertEqual(saved.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertIsNone(saved.execute("PRAGMA foreign_key_check").fetchone())
            content = saved.execute("SELECT data FROM reports WHERE task=?",(task,)).fetchone()[0]
        async def decrypt():
            return self.client.app.state.store.read(content)
        self.assertEqual(self.client.portal.call(decrypt)["input"],base.SAMPLE)

    def test_mysql_reconnect_and_transaction_rollback(self):
        async def verify():
            store = self.client.app.state.store
            try:
                with store.transaction():
                    store.execute("UPDATE accounts SET name=? WHERE id=?","回滚测试","buyer")
                    raise RuntimeError("rollback")
            except RuntimeError:
                pass
            before = store.one("SELECT name FROM accounts WHERE id=?","buyer")["name"]
            store.db.connection.close()
            after = store.one("SELECT name FROM accounts WHERE id=?","buyer")["name"]
            return before,after
        self.assertEqual(self.client.portal.call(verify),("buyer","buyer"))

    def test_mysql_migration_preserves_data_and_rejects_overwrite(self):
        self.route();self.seed()
        task = self.submit();self.node();self.approve(task)
        source = Path(self.temp.name)/"migration.sqlite"
        async def backup():
            with closing(sqlite3.connect(source)) as destination:
                self.client.app.state.store.backup(destination)
        self.client.portal.call(backup)
        target = "procurement_test_"+uuid.uuid4().hex[:12]
        self.addCleanup(self.drop_test_database,target)
        with patch.dict(os.environ,{"MYSQL_DATABASE":target,"PROCUREMENT_DATA_DIR":self.temp.name}):
            summary = migrate(source)
            with closing(sqlite3.connect(source)) as original:
                expected_tables = {row[0] for row in original.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            self.assertIn("knowledge_category_removals",expected_tables)
            self.assertEqual({row["table"] for row in summary},expected_tables)
            self.assertEqual(len(summary),len(expected_tables))
            self.assertTrue(all(row["verified"] for row in summary))
            self.assertEqual(migrate(source,verify_only=True),summary)
            with self.assertRaisesRegex(ValueError,"目标库已有数据"):
                migrate(source)
