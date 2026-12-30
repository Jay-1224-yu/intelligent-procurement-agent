import asyncio
import csv
import io
import posixpath
import re
from datetime import datetime
from hashlib import sha256
from pathlib import Path, PurePath
from zipfile import ZipFile

from defusedxml import ElementTree
from openpyxl import load_workbook
from pypdf import PdfReader

from backend.domain.procurement_rules import Knowledge
from backend.infrastructure.database import Issue
from backend.services.markdown_knowledge import HEADER, MAX_MARKDOWN_BYTES, commit_import, parse_markdown, resolve_category
from backend.services.workflow import BUSINESS_TZ
from backend.services.pdf_ocr import pdf_parts


MAX_UPLOAD_BYTES = MAX_MARKDOWN_BYTES
MAX_PDF_BYTES = 512 * 1024 * 1024
MAX_TEXT_CHARS = 10_000_000
EXTENSIONS = {"docx", "pdf", "md", "txt", "xlsx", "csv", "pptx"}
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def clean_filename(filename):
    return PurePath((filename or "").replace("\\", "/")).name[:180]


def extension_of(filename):
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def decode_text(content):
    for encoding in ("utf-8-sig", "utf-16" if content.startswith((b"\xff\xfe", b"\xfe\xff")) else "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeError:
            pass
    raise Issue(400, "文本编码无法识别，请另存为 UTF-8 后上传。", "INVALID_ENCODING")


def checked_text(parts):
    total = 0
    output = []
    for part in parts:
        total += len(part) + 2
        if total > MAX_TEXT_CHARS:
            raise Issue(413, "提取的正文超过 1000 万字符，请拆分文件后上传。", "TEXT_TOO_LARGE")
        output.append(part)
    return "\n\n".join(output)


def word_parts(package):
    root = ElementTree.fromstring(package.read("word/document.xml"))
    for paragraph in root.iter(WORD + "p"):
        text = "".join(node.text or "" if node.tag == WORD + "t" else "\t" if node.tag == WORD + "tab" else "\n"
                       for node in paragraph.iter() if node.tag in (WORD+"t", WORD+"tab", WORD+"br"))
        style = paragraph.find(WORD + "pPr/" + WORD + "pStyle")
        if style is not None:
            match = re.search(r"(?:Heading|标题)\s*([1-6])", style.get(WORD + "val", ""), re.I)
            if match:
                text = "#" * int(match[1]) + " " + text
        if text.strip():
            yield text


def slide_parts(package):
    presentation = ElementTree.fromstring(package.read("ppt/presentation.xml"))
    relationships = ElementTree.fromstring(package.read("ppt/_rels/presentation.xml.rels"))
    targets = {node.get("Id"): node.get("Target") for node in relationships if node.get("TargetMode") != "External"}
    for number, slide in enumerate(presentation.findall(".//{http://schemas.openxmlformats.org/presentationml/2006/main}sldId"), 1):
        target = targets[slide.get(REL + "id")]
        filename = target.lstrip("/") if target.startswith("/") else posixpath.normpath("ppt/" + target)
        root = ElementTree.fromstring(package.read(filename))
        text = "\n".join("".join(node.text or "" for node in paragraph.iter(DRAWING + "t")) for paragraph in root.iter(DRAWING + "p"))
        if text.strip():
            yield f"# 第 {number} 页\n{text}"


def spreadsheet_parts(content):
    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in workbook:
            started = False
            sheet.reset_dimensions()
            for row in sheet.iter_rows(values_only=True):
                if any(value is not None for value in row):
                    if not started:
                        yield "# " + sheet.title
                        started = True
                    yield " | ".join("" if value is None else str(value) for value in row)
    finally:
        workbook.close()


def extract_text(filename, content, *, report=None, progress=None):
    if report is None:
        report = {}
    extension = extension_of(filename)
    if extension not in EXTENSIONS:
        raise Issue(400, "支持 DOCX、PDF、MD、TXT、XLSX、CSV、PPTX 文件。", "INVALID_FILE_TYPE")
    source_path = content if isinstance(content, Path) else None
    size = source_path.stat().st_size if source_path else len(content)
    limit = MAX_PDF_BYTES if extension == "pdf" else MAX_UPLOAD_BYTES
    if size > limit:
        raise Issue(413, f"文件不能超过 {limit // 1024 // 1024} MiB。", "PAYLOAD_TOO_LARGE")
    if not size:
        raise Issue(400, "文件为空，请重新选择。", "EMPTY_FILE")
    try:
        if extension in ("md", "txt", "csv"):
            if source_path:
                content = source_path.read_bytes()
            text = decode_text(content)
            if extension == "csv":
                text = checked_text(" | ".join(row) for row in csv.reader(io.StringIO(text)))
        elif extension == "pdf":
            reader = PdfReader(str(source_path) if source_path else io.BytesIO(content))
            if reader.is_encrypted:
                raise Issue(400, "PDF 已加密，请解除密码后上传。", "ENCRYPTED_FILE")
            try:
                text = checked_text(pdf_parts(reader, str(source_path) if source_path else content, report, progress=progress))
            finally:
                reader.close()
        else:
            with ZipFile(source_path if source_path else io.BytesIO(content)) as package:
                if sum(item.file_size for item in package.infolist()) > 512 * 1024 * 1024:
                    raise Issue(413, "文件解压后过大，请拆分后上传。", "EXPANDED_FILE_TOO_LARGE")
                if extension == "docx":
                    text = checked_text(word_parts(package))
                elif extension == "pptx":
                    text = checked_text(slide_parts(package))
                else:
                    text = checked_text(spreadsheet_parts(source_path.read_bytes() if source_path else content))
    except Issue:
        raise
    except Exception as error:
        raise Issue(400, "文件内容无法解析，请检查格式、文件是否损坏或加密。", "INVALID_DOCUMENT") from error
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()
    if not text:
        raise Issue(400, "未提取到文字，请检查文件是否为空白或扫描内容是否清晰。", "NO_TEXT")
    if len(text) > MAX_TEXT_CHARS:
        raise Issue(413, "提取的正文超过 1000 万字符，请拆分文件后上传。", "TEXT_TOO_LARGE")
    return text


def document_records(text, filename, category, *, ocr_pages=0):
    prefix = "FILE-" + sha256((category["id"] + "\0" + filename).encode()).hexdigest()[:28] + "-"
    parsed = []
    offset = 0
    while offset < len(text):
        stop = min(offset + 16000, len(text))
        if stop < len(text):
            boundary = text.rfind("\n", offset + 8000, stop)
            if boundary >= 0:
                stop = boundary + 1
        body = text[offset:stop].strip()
        if body:
            number = len(parsed) + 1
            payload = Knowledge.model_validate({
                "kind": "policy", "collection": category["id"], "title": f"{filename[:75]} · {number}",
                "tags": f"文件资料，{category['name']}，{extension_of(filename).upper()}",
                "body": body, "source": f"{filename} · 字符 {offset+1}–{stop}" + (" · 本地OCR" if ocr_pages else ""),
                "date": datetime.now(BUSINESS_TZ).date(), "model_allowed": False,
            }).model_dump(mode="json")
            parsed.append((prefix + str(number), payload))
        offset = stop
    return prefix, parsed


def content_digest(content):
    if isinstance(content, Path):
        with content.open("rb") as source:
            from hashlib import file_digest
            return file_digest(source, "sha256").hexdigest()
    return sha256(content).hexdigest()


async def import_document(store, models, org, *, filename, content, split_method="current", progress=None, **category_fields):
    if split_method not in ("current", "paragraph", "heading"):
        raise Issue(400, "请选择有效的切分方式。", "INVALID_SPLIT_METHOD")
    filename = clean_filename(filename)
    category, create_category = resolve_category(store, org, **category_fields)
    report = {}
    text = await asyncio.to_thread(extract_text, filename, content, report=report, progress=progress)
    structured = any(HEADER.fullmatch(line) for line in text.splitlines()) and "供应商名称：" in text
    if structured:
        parsed, suppliers = parse_markdown(text, source_file=filename, collection=category["id"], category_name=category["name"])
        prefix = None
    else:
        prefix, parsed = document_records(text, filename, category, ocr_pages=report.get("ocr_pages", 0))
        suppliers = []
    if progress:
        progress("indexing", 0, 0)
    digest_value = await asyncio.to_thread(content_digest, content)
    result = await commit_import(store, models, org, filename=filename, parsed=parsed, suppliers=suppliers,
                               category=category, create_category=create_category, digest_value=digest_value,
                               split_method=split_method, source_prefix=prefix)
    return {**result, **report}
