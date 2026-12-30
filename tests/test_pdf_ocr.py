import io
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter

from backend.infrastructure.database import Issue
from backend.services.document_upload import extract_text
from backend.services.pdf_ocr import PdfOcrSession, format_lines, recognize_image
from tests import test_document_upload as uploads
from tests import test_workbench as fixtures


OCR_TEXT = "# 第一章采购管理要求\n\n打印机采购数量为100台，质保期限为3年。\n\n交货期为10个工作日，验收完成后付款。"


def scanned_pdf():
    image = Image.new("RGB", (1600, 2100), "white")
    try:
        font_path = Path("C:/Windows/Fonts/msyh.ttc")
        font = ImageFont.truetype(str(font_path), 44) if font_path.exists() else ImageFont.load_default(size=40)
        draw = ImageDraw.Draw(image)
        lines = ["第一章 采购管理要求", "打印机采购数量为100台，质保期限为3年。", "交货期为10个工作日，验收完成后付款。"] if font_path.exists() else ["PROCUREMENT POLICY", "Printer quantity 100, warranty 3 years", "Delivery in 10 working days"]
        for index, line in enumerate(lines):
            draw.text((100, 120+index*110), line, font=font, fill="black")
        output = io.BytesIO()
        image.save(output, "PDF", resolution=150)
        return output.getvalue()
    finally:
        image.close()


def mixed_pdf():
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(uploads.pdf_file())))
    writer.append(PdfReader(io.BytesIO(scanned_pdf())))
    writer.add_blank_page(width=300, height=300)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class PdfOcrTests(unittest.TestCase):
    def test_scanned_page_uses_ocr_and_closes_temporary_files(self):
        report = {}
        paths = []

        def recognize(path, timeout, **kwargs):
            paths.append(path)
            self.assertTrue(path.is_file())
            self.assertGreater(timeout, 0)
            return OCR_TEXT

        with mock.patch("backend.services.pdf_ocr.recognize_image", side_effect=recognize):
            text = extract_text("扫描.pdf", scanned_pdf(), report=report)
        self.assertEqual(text, OCR_TEXT)
        self.assertEqual(report, {"pdf_pages": 1, "ocr_pages": 1})
        self.assertFalse(paths[0].parent.exists())

    def test_mixed_pdf_preserves_native_order_and_skips_blank_page(self):
        report = {}
        with mock.patch("backend.services.pdf_ocr.recognize_image", return_value=OCR_TEXT) as recognize:
            text = extract_text("混合.pdf", mixed_pdf(), report=report)
        self.assertEqual(recognize.call_count, 1)
        self.assertTrue(text.startswith("Procurement document"))
        self.assertIn("100台", text)
        self.assertEqual(report, {"pdf_pages": 3, "ocr_pages": 1})

    def test_native_pdf_does_not_start_ocr(self):
        with mock.patch("backend.services.pdf_ocr.recognize_image") as recognize:
            self.assertIn("Procurement document", extract_text("文字.pdf", uploads.pdf_file()))
        recognize.assert_not_called()

    def test_scan_with_existing_long_watermark_still_runs_ocr(self):
        writer = PdfWriter()
        writer.append(PdfReader(io.BytesIO(scanned_pdf())))
        native = PdfReader(io.BytesIO(uploads.pdf_file())).pages[0]
        native["/Contents"].get_object().set_data(b"BT /F1 12 Tf 10 200 Td (" + b"watermark " * 12 + b") Tj ET")
        writer.pages[0].merge_page(native)
        output = io.BytesIO()
        writer.write(output)
        with mock.patch("backend.services.pdf_ocr.recognize_image", return_value=OCR_TEXT) as recognize:
            text = extract_text("带水印.pdf", output.getvalue())
        recognize.assert_called_once()
        self.assertIn("100台", text)
        self.assertIn("watermark", text)

    def test_ocr_error_does_not_return_partial_native_text(self):
        with mock.patch("backend.services.pdf_ocr.recognize_image", side_effect=Issue(503, "unavailable", "OCR_UNAVAILABLE")):
            with self.assertRaises(Issue) as raised:
                extract_text("混合.pdf", mixed_pdf())
        self.assertEqual(raised.exception.code, "OCR_UNAVAILABLE")

    def test_no_text_page_limit_and_timeout_are_clear_errors(self):
        for outcome, code in [("", "OCR_NO_TEXT"), (Issue(504, "timeout", "OCR_TIMEOUT"), "OCR_TIMEOUT")]:
            with mock.patch("backend.services.pdf_ocr.recognize_image", side_effect=outcome if isinstance(outcome, Issue) else None, return_value=outcome):
                with self.assertRaises(Issue) as raised:
                    extract_text("扫描.pdf", scanned_pdf())
                self.assertEqual(raised.exception.code, code)
        with mock.patch("backend.services.pdf_ocr.MAX_OCR_PAGES", 0):
            with self.assertRaises(Issue) as raised:
                extract_text("扫描.pdf", scanned_pdf())
            self.assertEqual(raised.exception.code, "OCR_PAGE_LIMIT")

    def test_layout_and_number_spacing(self):
        lines = [
            {"text": "第一章总则", "top": 10, "height": 40},
            {"words": [{"text": "1", "left": 0, "width": 10, "height": 20}, {"text": "0", "left": 12, "width": 10, "height": 20}, {"text": "台", "left": 24, "width": 20, "height": 20}], "top": 90, "height": 20},
            {"text": "另一段资料", "top": 150, "height": 20},
        ]
        self.assertEqual(format_lines(lines), "# 第一章总则\n\n10台\n\n另一段资料")

    @unittest.skipUnless(os.name == "nt", "Windows OCR subprocess contract")
    def test_background_process_timeout_and_missing_language(self):
        with mock.patch("backend.services.pdf_ocr.subprocess.run", side_effect=subprocess.TimeoutExpired("ocr", 1)) as run:
            with self.assertRaises(Issue) as raised:
                recognize_image(Path("sample.png"), 1)
            self.assertEqual(raised.exception.code, "OCR_TIMEOUT")
            self.assertEqual(run.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
            self.assertNotIn("shell", run.call_args.kwargs)
        with mock.patch("backend.services.pdf_ocr.subprocess.run", return_value=subprocess.CompletedProcess([], 1, '{"error":"OCR_LANGUAGE_UNAVAILABLE"}', "")):
            with self.assertRaises(Issue) as raised:
                recognize_image(Path("sample.png"), 1)
            self.assertEqual(raised.exception.code, "OCR_UNAVAILABLE")

    @unittest.skipUnless(os.getenv("TEST_REAL_OCR") == "1", "Set TEST_REAL_OCR=1 for installed Windows OCR")
    def test_real_chinese_scan_recognition(self):
        report = {}
        text = extract_text("扫描.pdf", scanned_pdf(), report=report)
        self.assertIn("100台", text)
        self.assertIn("10个工作日", text)
        self.assertIn("3年", text)
        self.assertTrue(text.startswith("# 第一章"))
        self.assertEqual(report["ocr_pages"], 1)


class PdfOcrUploadTests(unittest.TestCase):
    setUp = fixtures.WorkbenchTests.setUp
    call = fixtures.WorkbenchTests.call
    good = fixtures.WorkbenchTests.good
    parsed = fixtures.WorkbenchTests.parsed
    dash = fixtures.WorkbenchTests.dash
    upload = uploads.DocumentUploadTests.upload

    def test_ocr_flows_to_selected_split_and_existing_bge(self):
        content = scanned_pdf()
        for method in ("current", "paragraph", "heading"):
            with mock.patch("backend.services.pdf_ocr.recognize_image", return_value=OCR_TEXT):
                response = self.upload("扫描.pdf", content, category_name="扫描资料", split_method=method)
            self.assertEqual(response.status_code, 201, response.text)
            result = response.json()
            self.assertEqual((result["ocr_pages"], result["split_method"]), (1, method))
            self.assertGreater(result["vectors"], 0)
            doc = self.dash("proc")["kb"][0]
            self.assertIn("100台", doc["body"])
            self.assertIn("本地OCR", doc["source"])
            self.assertEqual(doc["split_method"], method)

    def test_ocr_or_bge_failure_leaves_no_partial_category_or_records(self):
        content = scanned_pdf()
        with mock.patch("backend.services.pdf_ocr.recognize_image", side_effect=Issue(503, "unavailable", "OCR_UNAVAILABLE")):
            response = self.upload("扫描.pdf", content)
        self.assertEqual(response.status_code, 503, response.text)
        self.client.app.state.core.models.embed_failure = True
        with mock.patch("backend.services.pdf_ocr.recognize_image", return_value=OCR_TEXT):
            response = self.upload("扫描.pdf", content)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(self.dash("proc")["kb"], [])
        self.assertFalse(any(category["name"] == "测试资料" for category in self.dash("proc")["knowledgeCategories"]))
