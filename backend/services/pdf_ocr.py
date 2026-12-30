import json
import logging
import os
from pathlib import Path
import re
import queue
from statistics import median
import subprocess
import tempfile
import threading
import time

import pypdfium2 as pdfium

from backend.infrastructure.database import Issue
from backend.logging_setup import event


log = logging.getLogger("procurement.knowledge")
MAX_OCR_PAGES = 1000
OCR_TIMEOUT_SECONDS = 300
MAX_OCR_TIMEOUT_SECONDS = 1800
PDFIUM_LOCK = threading.RLock()
OCR_SLOTS = threading.BoundedSemaphore(2)
SCRIPT = Path(__file__).resolve().parents[1] / "infrastructure/windows_ocr.ps1"


def line_text(line):
    words = line.get("words", [])
    if not words:
        text = line.get("text", "")
    else:
        text = ""
        previous = None
        for word in words:
            value = word["text"]
            gap = word["left"] - previous["left"] - previous["width"] if previous else 0
            close = previous and gap < max(previous["height"], word["height"]) * .5
            join = close and re.search(r"[\u3400-\u9fff\d，。；：、！？%]$", text) and re.match(r"[\u3400-\u9fff\d，。；：、！？%]", value)
            text += (" " if text and not join else "") + value
            previous = word
    return text.strip()


def format_lines(lines):
    typical_height = median(line.get("height", 0) for line in lines) if lines else 0
    parts = []
    previous = None
    for line in lines:
        text = line_text(line)
        if not text:
            continue
        if previous is not None:
            gap = line.get("top", 0) - previous.get("top", 0) - previous.get("height", 0)
            parts.append("\n\n" if gap > max(10, typical_height * .8) else "\n")
        if (len(text) < 80 and typical_height and line.get("height", 0) > typical_height * 1.4) or re.match(r"^第[一二三四五六七八九十百\d]+[章节]\s*", text):
            text = "# " + text
        parts.append(text)
        previous = line
    return "".join(parts)


class OcrWorker:
    """One hidden Windows OCR engine for all scanned pages of a PDF."""
    def __init__(self):
        self.process = None
        self.output = queue.Queue()
        self.reader = None
        self.acquired = False

    def recognize(self, image_path, timeout):
        if self.process is None:
            executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            if os.name != "nt" or not executable.is_file():
                raise Issue(503, "本地 OCR 需要 Windows OCR 引擎及简体中文语言组件。", "OCR_UNAVAILABLE")
            if not OCR_SLOTS.acquire(timeout=5):
                raise Issue(503, "本地 OCR 正在处理其他文件，请稍后重试。", "OCR_BUSY")
            self.acquired = True
            try:
                self.process = subprocess.Popen(
                    [str(executable), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-File", str(SCRIPT), "-Worker", "-LanguageTag", os.getenv("PDF_OCR_LANGUAGE", "zh-Hans-CN")],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", bufsize=1, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except OSError as error:
                self.close()
                raise Issue(503, "本地 OCR 引擎无法启动。", "OCR_UNAVAILABLE") from error

            def read_lines():
                try:
                    for line in self.process.stdout:
                        self.output.put(line)
                finally:
                    self.output.put(None)

            self.reader = threading.Thread(target=read_lines, daemon=True)
            self.reader.start()
        try:
            self.process.stdin.write(json.dumps({"path": str(image_path.resolve())}, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
            line = self.output.get(timeout=timeout)
            output = json.loads(line) if line else {}
            if "error" in output or "lines" not in output:
                raise Issue(503, "本地 OCR 引擎或语言组件不可用。", "OCR_UNAVAILABLE")
            return format_lines(output["lines"])
        except queue.Empty as error:
            self.close()
            raise Issue(504, "本地 OCR 识别超时，请拆分 PDF 后重试。", "OCR_TIMEOUT") from error
        except (OSError, ValueError) as error:
            self.close()
            raise Issue(503, "本地 OCR 进程中断，请重试。", "OCR_UNAVAILABLE") from error

    def close(self):
        if self.process is not None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            if self.reader:
                self.reader.join(timeout=1)
            self.process.stdout.close()
            self.process = None
        if self.acquired:
            OCR_SLOTS.release()
            self.acquired = False


def recognize_image(image_path, timeout, *, worker=None):
    if worker is not None:
        return worker.recognize(image_path, timeout)
    executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if os.name != "nt" or not executable.is_file():
        raise Issue(503, "本地 OCR 需要 Windows OCR 引擎及简体中文语言组件。", "OCR_UNAVAILABLE")
    if not OCR_SLOTS.acquire(timeout=5):
        raise Issue(503, "本地 OCR 正在处理其他文件，请稍后重试。", "OCR_BUSY")
    try:
        try:
            result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                     "-File", str(SCRIPT), "-ImagePath", str(image_path.resolve()),
                                     "-LanguageTag", os.getenv("PDF_OCR_LANGUAGE", "zh-Hans-CN")],
                                    capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as error:
            raise Issue(504, "本地 OCR 识别超时，请拆分 PDF 后重试。", "OCR_TIMEOUT") from error
        except OSError as error:
            raise Issue(503, "本地 OCR 引擎无法启动，请检查 Windows OCR 组件。", "OCR_UNAVAILABLE") from error
        try:
            output = json.loads(result.stdout)
        except (ValueError, TypeError) as error:
            raise Issue(503, "本地 OCR 未返回有效结果，请检查 Windows OCR 组件。", "OCR_UNAVAILABLE") from error
        if result.returncode or "error" in output:
            raise Issue(503, "本地 OCR 引擎或语言组件不可用，请检查 PDF_OCR_LANGUAGE 与已安装的 OCR 语言。", "OCR_UNAVAILABLE")
        return format_lines(output.get("lines", []))
    finally:
        OCR_SLOTS.release()


class PdfOcrSession:
    def __init__(self, content, *, page_count=0):
        self.content = content
        self.document = None
        self.directory = tempfile.TemporaryDirectory(prefix="procurement-ocr-")
        self.deadline = time.monotonic() + min(MAX_OCR_TIMEOUT_SECONDS, max(OCR_TIMEOUT_SECONDS, page_count * 5))
        self.worker = OcrWorker()
        self.pages = 0

    def has_scan_image(self, page_index):
        with PDFIUM_LOCK:
            if self.document is None:
                self.document = pdfium.PdfDocument(self.content)
            page = self.document[page_index]
            try:
                width, height = page.get_size()
                area = 0
                for image in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]):
                    left, bottom, right, top = image.get_bounds()
                    area += max(0, min(width, right)-max(0, left)) * max(0, min(height, top)-max(0, bottom))
                return area > width * height * .35
            finally:
                page.close()

    def recognize(self, page_index):
        if time.monotonic() >= self.deadline:
            raise Issue(504, "PDF 本地 OCR 处理超时，请拆分文件后重试。", "OCR_TIMEOUT")
        with PDFIUM_LOCK:
            if self.document is None:
                self.document = pdfium.PdfDocument(self.content)
            page = self.document[page_index]
            try:
                width, height = page.get_size()
                bitmap = page.render(scale=min(200 / 72, 2800 / max(width, height)), grayscale=True)
                try:
                    image = bitmap.to_pil().convert("L")
                finally:
                    bitmap.close()
            finally:
                page.close()
        try:
            darkest, lightest = image.getextrema()
            if darkest >= 245 or lightest - darkest < 5:
                return None
            if self.pages >= MAX_OCR_PAGES:
                raise Issue(413, f"单次最多识别 {MAX_OCR_PAGES} 个扫描页，请拆分 PDF 后上传。", "OCR_PAGE_LIMIT")
            self.pages += 1
            path = Path(self.directory.name) / "page.png"
            image.save(path)
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise Issue(504, "PDF 本地 OCR 处理超时，请拆分文件后重试。", "OCR_TIMEOUT")
            text = recognize_image(path, timeout=min(45, remaining), worker=self.worker)
            if not text.strip():
                raise Issue(400, f"PDF 第 {page_index+1} 页未识别到文字，请检查扫描清晰度或页面方向后重试。", "OCR_NO_TEXT")
            return text
        finally:
            image.close()
            (Path(self.directory.name) / "page.png").unlink(missing_ok=True)

    def close(self):
        try:
            with PDFIUM_LOCK:
                if self.document is not None:
                    self.document.close()
        finally:
            self.worker.close()
            self.directory.cleanup()


def pdf_parts(reader, content, report, *, progress=None):
    started = time.monotonic()
    session = None
    report.update(pdf_pages=len(reader.pages), ocr_pages=0)
    if progress:
        progress("extracting", 0, report["pdf_pages"])
    try:
        for index, page in enumerate(reader.pages):
            native = page.extract_text() or ""
            meaningful = len(re.sub(r"[\W_]", "", native))
            has_images = len(page.images) > 0
            needs_ocr = not native.strip() or (meaningful < 80 and has_images)
            if native.strip() and has_images and not needs_ocr:
                if session is None:
                    session = PdfOcrSession(content, page_count=report["pdf_pages"])
                needs_ocr = session.has_scan_image(index)
            if needs_ocr:
                if session is None:
                    session = PdfOcrSession(content, page_count=report["pdf_pages"])
                if progress:
                    progress("ocr", index, report["pdf_pages"])
                recognized = session.recognize(index)
                if recognized is not None:
                    normalized = re.sub(r"\W", "", recognized).casefold()
                    missing = [line for line in native.splitlines() if re.sub(r"\W", "", line) and re.sub(r"\W", "", line).casefold() not in normalized]
                    if missing:
                        recognized += "\n\n" + "\n".join(missing)
                    native = recognized
                    report["ocr_pages"] += 1
            if progress:
                progress("extracting", index + 1, report["pdf_pages"])
            yield native
    finally:
        if session is not None:
            session.close()
            event(log, "kb.ocr", pages=report["pdf_pages"], ocr_pages=report["ocr_pages"],
                  elapsed_ms=round((time.monotonic()-started)*1000), engine="windows-local")
