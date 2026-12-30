import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZipFile

from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.infrastructure.model_services import segments
from backend.services.document_upload import MAX_UPLOAD_BYTES, extract_text, import_document
from backend.infrastructure.database import Issue
from backend.infrastructure.upload_limits import UploadSizeLimit
from tests import test_workbench as fixtures


def package(entries):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for filename, text in entries.items():
            archive.writestr(filename, text)
    return output.getvalue()


def pdf_file():
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 200 Td (Procurement document) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def format_files():
    workbook = Workbook()
    workbook.active.append(["采购资料", "打印机", 100])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return {
        "md": ("# 采购说明\n\n打印机采购资料".encode(), "打印机采购资料"),
        "txt": ("打印机采购资料".encode(), "打印机采购资料"),
        "csv": ("名称,数量\n打印机,100".encode(), "打印机 | 100"),
        "xlsx": (output.getvalue(), "打印机 | 100"),
        "pdf": (pdf_file(), "Procurement document"),
        "docx": (package({"word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>采购说明</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>打印机采购资料</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>'}), "打印机采购资料"),
        "pptx": (package({
            "ppt/presentation.xml": '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels": '<Relationships><Relationship Id="rId1" Target="slides/slide1.xml"/></Relationships>',
            "ppt/slides/slide1.xml": '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p><a:r><a:t>打印机采购资料</a:t></a:r></a:p></p:sld>',
        }), "打印机采购资料"),
    }


class ExtractionTests(unittest.TestCase):
    def test_formats_and_table_content(self):
        for extension, (content, expected) in format_files().items():
            with self.subTest(extension=extension):
                self.assertIn(expected, extract_text("资料."+extension, content))

    def test_empty_corrupt_encrypted_and_scanned_files(self):
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        blank = io.BytesIO()
        writer.write(blank)
        writer.encrypt("password")
        encrypted = io.BytesIO()
        writer.write(encrypted)
        for name, content, code in [("空.txt", b"", "EMPTY_FILE"), ("坏.docx", b"invalid", "INVALID_DOCUMENT"),
                                    ("扫描.pdf", blank.getvalue(), "NO_TEXT"), ("加密.pdf", encrypted.getvalue(), "ENCRYPTED_FILE"),
                                    ("错误.exe", b"text", "INVALID_FILE_TYPE")]:
            with self.subTest(name=name), self.assertRaises(Issue) as raised:
                extract_text(name, content)
            self.assertEqual(raised.exception.code, code)

    def test_split_offsets_and_default_compatibility(self):
        text = "前言\n\n# 第一章\n" + "甲" * 1200 + "\n\n## 第二节\n末段内容"
        self.assertEqual(segments(text), [(start, text[start:start+850]) for start in range(0, len(text), 750)])
        for method in ("paragraph", "heading"):
            parts = segments(text, method)
            for offset, part in parts:
                self.assertEqual(text[offset:offset+len(part)], part)
                self.assertLessEqual(len(part), 850)
            covered = set()
            for offset, part in parts:
                covered.update(range(offset, offset+len(part)))
            self.assertTrue(all(index in covered for index, value in enumerate(text) if not value.isspace()))
        self.assertTrue(any(part.startswith("## 第二节") for _, part in segments(text, "heading")))


class UploadStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_without_content_length_is_limited(self):
        messages = iter([{"type": "http.request", "body": b"a" * 16, "more_body": True},
                         {"type": "http.request", "body": b"b" * 17, "more_body": False}])
        responses = []

        async def receive():
            return next(messages)

        async def send(message):
            responses.append(message)

        async def application(scope, receive, send):
            while (await receive()).get("more_body"):
                pass

        await UploadSizeLimit(application, 32)({"type": "http", "path": "/api/knowledge/import-file"}, receive, send)
        self.assertEqual(responses[0]["status"], 413)


class DocumentUploadTests(unittest.TestCase):
    setUp = fixtures.WorkbenchTests.setUp
    call = fixtures.WorkbenchTests.call
    good = fixtures.WorkbenchTests.good
    parsed = fixtures.WorkbenchTests.parsed
    dash = fixtures.WorkbenchTests.dash

    def upload(self, filename, content, **fields):
        return self.client.post("/api/knowledge/import-file", headers=self.headers["proc"],
                                files={"file": (filename, content, "application/octet-stream")},
                                data=fields or {"category_name": "测试资料", "group_name": "采购资料"})

    def test_seven_formats_persist_vectors_and_categories(self):
        for extension, (content, expected) in format_files().items():
            with self.subTest(extension=extension):
                response = self.upload("资料."+extension, content)
                self.assertEqual(response.status_code, 201, response.text)
                result = response.json()
                self.assertGreater(result["vectors"], 0)
                docs = [doc for doc in self.dash("proc")["kb"] if doc["source"].startswith("资料."+extension)]
                self.assertIn(expected, docs[0]["body"])
                store = self.client.app.state.store
                vector = self.client.portal.call(lambda: store.one("SELECT model FROM vectors WHERE org=? AND id=? AND rev=?", "org1", docs[0]["id"], docs[0]["rev"]))
                self.assertEqual(vector["model"], "fixture-bge")

    def test_changed_split_reindexes_unchanged_upload_does_not(self):
        content = "# 第一章\n第一段\n\n第二段\n\n# 第二章\n第三段".encode()
        first = self.upload("规则.md", content).json()
        category = first["category"]["id"]
        repeated = self.upload("规则.md", content, category_id=category).json()
        self.assertEqual(repeated["status"], "unchanged")
        for method, revision in [("paragraph", 2), ("heading", 3)]:
            response = self.upload("规则.md", content, category_id=category, split_method=method)
            self.assertEqual(response.status_code, 201, response.text)
            doc = self.dash("proc")["kb"][0]
            self.assertEqual((doc["rev"], doc["split_method"]), (revision, method))
            store = self.client.app.state.store
            row = self.client.portal.call(lambda: store.one("SELECT data FROM vectors WHERE org=? AND id=? AND rev=?", "org1", doc["id"], revision))
            self.assertEqual([(part[0], part[1]) for part in store.read(row["data"])], segments(doc["body"], method))

    def test_bge_failure_rolls_back_category_documents_and_vectors(self):
        self.client.app.state.core.models.embed_failure = True
        response = self.upload("失败.txt", b"procurement")
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(self.dash("proc")["kb"], [])
        self.assertFalse(any(category["name"] == "测试资料" for category in self.dash("proc")["knowledgeCategories"]))
        self.assertIsNone(self.client.portal.call(lambda: self.client.app.state.store.one("SELECT id FROM vectors LIMIT 1")))

    def test_permission_category_and_split_validation(self):
        response = self.client.post("/api/knowledge/import-file", headers=self.headers["buyer"], files={"file": ("资料.txt", b"sample")}, data={"category_name": "测试资料"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.upload("资料.txt", b"sample", category_id="missing").status_code, 400)
        self.assertEqual(self.upload("资料.txt", b"sample", category_name="测试资料", split_method="unknown").status_code, 400)
        self.assertEqual(self.upload("资料.txt", b"sample", category_name=" ").status_code, 400)

    def test_actual_100mb_boundary(self):
        with tempfile.TemporaryFile() as source:
            source.write(b"sample")
            source.truncate(MAX_UPLOAD_BYTES)
            source.seek(0)
            response = self.upload("大文件.txt", source)
            self.assertEqual(response.status_code, 201, response.text)
            source.truncate(MAX_UPLOAD_BYTES+1)
            source.seek(0)
            response = self.upload("超限.txt", source)
            self.assertEqual(response.status_code, 413, response.text)

    def test_long_file_split_batches_and_shorter_replacement(self):
        models = self.client.app.state.core.models
        with mock.patch.object(models, "embed", wraps=models.embed) as embed:
            response = self.upload("长资料.txt", ("甲" * 40000).encode())
            self.assertEqual(response.status_code, 201, response.text)
            self.assertTrue(all(len(call.args[0]) <= 32 for call in embed.call_args_list))
        docs = self.dash("proc")["kb"]
        self.assertEqual(len(docs), 3)
        response = self.upload("长资料.txt", "新正文".encode(), category_id=response.json()["category"]["id"])
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual([doc["body"] for doc in self.dash("buyer")["kb"]], ["新正文"])

    def test_supplier_template_preserves_existing_extraction(self):
        text = (Path(__file__).resolve().parents[1]/"examples/笔记本电脑.md").read_text(encoding="utf-8-sig")
        start = text.index("## ")
        stop = text.index("## ", start+3)
        response = self.upload("供应商.md", text[start:stop].encode(), category_name="笔记本电脑", split_method="heading")
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["suppliers"], 1)
        self.assertEqual({doc["kind"] for doc in self.dash("proc")["kb"]}, {"supplier", "price"})

    def test_concurrent_replacement_returns_conflict_without_partial_records(self):
        initial = self.upload("并发.txt", b"initial").json()

        async def race():
            class RacingModels(fixtures.FixtureModels):
                def __init__(self):
                    super().__init__()
                    self.arrived = 0
                    self.ready = asyncio.Event()

                async def embed(self, texts):
                    self.arrived += 1
                    if self.arrived == 2:
                        self.ready.set()
                    await self.ready.wait()
                    return [[1, 1] for _ in texts], 1

            models = RacingModels()
            try:
                results = await asyncio.gather(*(
                    import_document(self.client.app.state.store, models, "org1", filename="并发.txt", content=content,
                                    category_id=initial["category"]["id"])
                    for content in (b"replacement A", b"replacement B")), return_exceptions=True)
                self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
                rejected = next(result for result in results if isinstance(result, Issue))
                self.assertEqual(rejected.code, "VERSION_CONFLICT")
            finally:
                await models.close()

        self.client.portal.call(race)
        self.assertEqual(len(self.dash("proc")["kb"]), 1)

    def test_oversized_supplier_section_returns_validation_error(self):
        text = (Path(__file__).resolve().parents[1]/"examples/笔记本电脑.md").read_text(encoding="utf-8-sig")
        start = text.index("## ")
        stop = text.index("## ", start+3)
        content = text[start:stop].replace("产品规格：", "产品规格：" + "甲" * 18001).encode()
        response = self.upload("模板.md", content)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["code"], "INVALID_MARKDOWN")
