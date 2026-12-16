from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

import httpx
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.rag.document_text import (
    MAX_EXTRACTED_TEXT_CHARS,
    MAX_EXTRACTED_TEXT_UTF8_BYTES,
    MAX_UPLOAD_FILE_BYTES,
    WORD_NS,
    DocumentExtractionError,
    extract_document_text,
    read_document_bytes,
    read_index_text,
)
from backend.config import settings


def word_file():
    buffer = BytesIO()
    namespace = WORD_NS[1:-1]
    with ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", f'''<w:document xmlns:w="{namespace}"><w:body>
            <w:p><w:r><w:t>年度</w:t></w:r><w:r><w:t>差旅制度</w:t></w:r></w:p>
            <w:tbl><w:tr><w:tc><w:p><w:r><w:t>差旅报销提交行程单和发票</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
            </w:body></w:document>'''.encode())
    return buffer.getvalue()


def pdf_file(*, with_text=True):
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=200)
    if with_text:
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })}),
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 20 Tf 30 100 Td (Travel approval requires a receipt.) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def image_file(image_format="PNG"):
    buffer = BytesIO()
    image = Image.new("RGB", (720, 160), "white")
    ImageDraw.Draw(image).text((36, 38), "Invoice 2026", fill="black", font=ImageFont.load_default(size=56))
    image.save(buffer, format=image_format)
    return buffer.getvalue()


class DocumentTextTests(TestCase):
    def setUp(self):
        self.enterContext(patch("backend.rag.document_text.settings", replace(settings, document_parser="local")))

    def test_index_input_reads_binary_or_already_extracted_text(self):
        self.assertEqual(read_index_text("制度.docx", word_file()), "年度差旅制度\n差旅报销提交行程单和发票")
        data = "\ufeff  # 标题\r\n\x00说明  ".encode()
        for filename, extracted in [("制度.MD", False), ("制度.pdf", True)]:
            self.assertEqual(read_index_text(filename, data, extracted_text=extracted), "# 标题\r\n说明")

    def test_word_preserves_paragraphs_and_table_text(self):
        self.assertEqual(extract_document_text("制度.DOCX", word_file()), "年度差旅制度\n差旅报销提交行程单和发票")

    def test_word_keeps_heading_and_table_cell_boundaries_in_order(self):
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", f"""<w:document xmlns:w="{WORD_NS[1:-1]}"><w:body>
                <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>限额</w:t></w:r></w:p>
                <w:tbl><w:sdt><w:sdtContent><w:tr>
                    <w:tc><w:p><w:r><w:t>住宿</w:t></w:r></w:p></w:tc>
                    <w:tc><w:p><w:r><w:t>300 元</w:t></w:r></w:p></w:tc>
                </w:tr></w:sdtContent></w:sdt></w:tbl>
                <w:p><w:r><w:t>保留发票</w:t></w:r></w:p>
            </w:body></w:document>""")
        self.assertEqual(read_index_text("制度.docx", buffer.getvalue()), "## 限额\n住宿\t300 元\n保留发票")

    def test_index_text_errors_are_actionable(self):
        for data, message, status in [
            (b"\x00 ", "文本文件为空", 422), (b"\xff", "UTF-8", 422),
            (b"x" * (MAX_UPLOAD_FILE_BYTES + 1), "大小限制", 413),
        ]:
            with self.subTest(status=status), self.assertRaisesRegex(DocumentExtractionError, message) as error:
                read_index_text("制度.md", data)
            self.assertEqual(error.exception.status, status)

    def test_index_checks_byte_limit_for_each_input_source_before_cleaning(self):
        for filename, extracted, limit in [
            ("制度.md", False, MAX_UPLOAD_FILE_BYTES),
            ("制度.docx", True, MAX_EXTRACTED_TEXT_UTF8_BYTES),
        ]:
            with self.subTest(filename=filename):
                count, remainder = divmod(limit, 3)
                text = "中" * count + "x" * remainder
                data = text.encode("utf-8")
                self.assertEqual(len(data), limit)
                self.assertEqual(read_index_text(filename, data, extracted_text=extracted), text)
                with self.assertRaisesRegex(DocumentExtractionError, "大小限制") as error:
                    read_index_text(filename, data + b" ", extracted_text=extracted)
                self.assertEqual(error.exception.status, 413)

    def test_local_extraction_checks_characters_and_index_checks_utf8_bytes(self):
        text = "中" * MAX_EXTRACTED_TEXT_CHARS
        with patch("backend.rag.document_text._word_text", return_value=text) as parse:
            result = extract_document_text("制度.docx", b"x" * MAX_UPLOAD_FILE_BYTES)
            self.assertEqual(result, text)
            data = result.encode("utf-8")
            self.assertGreater(len(data), MAX_EXTRACTED_TEXT_UTF8_BYTES)
            with self.assertRaisesRegex(DocumentExtractionError, "大小限制") as error:
                read_index_text("制度.docx", data, extracted_text=True)
            self.assertEqual(error.exception.status, 413)

            parse.return_value = text + "x"
            with self.assertRaisesRegex(DocumentExtractionError, "提取的正文过大") as error:
                extract_document_text("制度.docx", b"word")
            self.assertEqual(error.exception.status, 422)

    def test_pdf_extracts_text_and_rejects_textless_pdf(self):
        self.assertIn("Travel approval requires a receipt.", extract_document_text("policy.pdf", pdf_file()))
        with self.assertRaisesRegex(DocumentExtractionError, "没有可提取文字"):
            extract_document_text("scan.pdf", pdf_file(with_text=False))

    def test_pdf_conservative_count_includes_first_page_and_empty_pages(self):
        with patch("backend.rag.document_text._open_pdf") as open_pdf:
            # 三页各预留两个换行符，末页再计一个字符，累计恰好达到上限。
            first = Mock()
            first.extract_text.return_value = "中" * (MAX_EXTRACTED_TEXT_CHARS - 7)
            blank = Mock()
            blank.extract_text.return_value = "  "
            last = Mock()
            last.extract_text.return_value = "文"
            open_pdf.return_value.pages = [first, blank, last]
            self.assertEqual(extract_document_text("制度.pdf", b"pdf"), first.extract_text.return_value + "\n\n文")

            last.extract_text.return_value = "文x"
            with self.assertRaisesRegex(DocumentExtractionError, "PDF 正文过大") as error:
                extract_document_text("制度.pdf", b"pdf")
            self.assertEqual(error.exception.status, 422)

    def test_recognizes_images_using_bundled_ocr(self):
        for name, image_format in [("scan.png", "PNG"), ("scan.jpg", "JPEG"), ("scan.webp", "WEBP")]:
            with self.subTest(name=name):
                self.assertIn("Invoice 2026", extract_document_text(name, image_file(image_format)))

    def test_limit_and_malformed_or_renamed_files(self):
        for name, data, status in [
            ("legacy.doc", b"fake", 415), ("missing.docx", b"", 422), ("renamed.pdf", word_file(), 422),
            ("renamed.jpg", image_file(), 422), ("oversized.pdf", b"x" * (MAX_UPLOAD_FILE_BYTES + 1), 413),
        ]:
            with self.subTest(name=name), self.assertRaises(DocumentExtractionError) as error:
                extract_document_text(name, data)
            self.assertEqual(error.exception.status, status)


class DocumentUploadStreamTests(IsolatedAsyncioTestCase):
    async def test_upload_accepts_exact_limit_and_rejects_before_reading_more(self):
        async def stream(*parts):
            for part in parts:
                if part is None:
                    self.fail("超限后仍然读取了后续内容")
                yield part

        first = b"x" * (MAX_UPLOAD_FILE_BYTES - 1)
        self.assertEqual(await read_document_bytes(stream(first, b"y"), size_error="上传超限"), first + b"y")
        with self.assertRaisesRegex(DocumentExtractionError, "上传超限") as error:
            await read_document_bytes(stream(first, b"yz", None), size_error="上传超限")
        self.assertEqual(error.exception.status, 413)


class MinerUDocumentTests(TestCase):
    def setUp(self):
        self.enterContext(patch("backend.rag.document_text.settings", replace(
            settings, document_parser="mineru", mineru_token="test-token",
        )))

    def test_mineru_checks_utf8_byte_limit_after_cleaning(self):
        count, remainder = divmod(MAX_EXTRACTED_TEXT_UTF8_BYTES, 3)
        text = "中" * count + "x" * remainder
        self.assertLess(len(text), MAX_EXTRACTED_TEXT_CHARS)
        self.assertEqual(len(text.encode("utf-8")), MAX_EXTRACTED_TEXT_UTF8_BYTES)
        with patch("backend.rag.document_text._mineru_markdown", return_value=" \x00" + text) as parse:
            result = extract_document_text("制度.docx", b"word")
            self.assertEqual(result, text)
            self.assertEqual(read_index_text("制度.docx", result.encode("utf-8"), extracted_text=True), text)

            parse.return_value = text + "x"
            with self.assertRaisesRegex(DocumentExtractionError, "提取的正文过大") as error:
                extract_document_text("制度.docx", b"word")
            self.assertEqual(error.exception.status, 422)

    def test_course_sdk_returns_markdown_for_scanned_pdf_and_office_formats(self):
        markdown = "# 差旅制度\n\n| 项目 | 上限 |\n| --- | --- |\n| 住宿 | 300 元 |"
        for extension, data in [
            (".pdf", pdf_file(with_text=False)),
            (".docx", word_file()),
            (".pptx", b"office-fixture"),
        ]:
            with self.subTest(extension=extension), patch("mineru.MinerU") as constructor:
                client = constructor.return_value.__enter__.return_value

                def extract(path, *, timeout):
                    self.assertEqual(Path(path).name, f"document{extension}")
                    self.assertEqual(Path(path).read_bytes(), data)
                    self.assertEqual(timeout, 90)
                    return SimpleNamespace(state="done", markdown=markdown)

                client.extract.side_effect = extract
                self.assertEqual(extract_document_text(f"原始文件{extension}", data), markdown)
                constructor.assert_called_once_with("test-token")
                constructor.return_value.__exit__.assert_called_once()
                self.assertFalse(Path(client.extract.call_args.args[0]).exists())

    def test_missing_token_is_rejected_without_creating_sdk_client(self):
        with patch("backend.rag.document_text.settings", replace(settings, document_parser="mineru", mineru_token=None)):
            with self.assertRaisesRegex(DocumentExtractionError, "MINERU_TOKEN") as error:
                extract_document_text("test.docx", word_file())
        self.assertEqual(error.exception.status, 503)

    def test_timeout_and_failed_result_do_not_return_markdown(self):
        with patch("mineru.MinerU") as constructor:
            client = constructor.return_value.__enter__.return_value
            client.extract.side_effect = httpx.ReadTimeout("内部错误详情")
            with self.assertRaisesRegex(DocumentExtractionError, "超时") as error:
                extract_document_text("test.docx", word_file())
            self.assertEqual(error.exception.status, 504)
            client.extract.side_effect = None
            client.extract.return_value = SimpleNamespace(state="failed", markdown="不应入库")
            with self.assertRaisesRegex(DocumentExtractionError, "未能解析"):
                extract_document_text("test.docx", word_file())
