from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.rag.document_text import (
    MAX_DOCUMENT_BYTES, WORD_NS, DocumentExtractionError, extract_document_text, read_document_bytes, read_index_text,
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
            (b"x" * (MAX_DOCUMENT_BYTES + 1), "大小限制", 413),
        ]:
            with self.subTest(status=status), self.assertRaisesRegex(DocumentExtractionError, message) as error:
                read_index_text("制度.md", data)
            self.assertEqual(error.exception.status, status)


    def test_pdf_extracts_text_and_rejects_textless_pdf(self):
        self.assertIn("Travel approval requires a receipt.", extract_document_text("policy.pdf", pdf_file()))
        with self.assertRaisesRegex(DocumentExtractionError, "没有可提取文字"):
            extract_document_text("scan.pdf", pdf_file(with_text=False))

    def test_recognizes_images_using_bundled_ocr(self):
        for name, image_format in [("scan.png", "PNG"), ("scan.jpg", "JPEG"), ("scan.webp", "WEBP")]:
            with self.subTest(name=name):
                self.assertIn("Invoice 2026", extract_document_text(name, image_file(image_format)))

    def test_limit_and_malformed_or_renamed_files(self):
        for name, data, status in [
            ("legacy.doc", b"fake", 415), ("missing.docx", b"", 422), ("renamed.pdf", word_file(), 422),
            ("renamed.jpg", image_file(), 422), ("oversized.pdf", b"x" * (MAX_DOCUMENT_BYTES + 1), 413),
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

        first = b"x" * (MAX_DOCUMENT_BYTES - 1)
        self.assertEqual(await read_document_bytes(stream(first, b"y"), size_error="上传超限"), first + b"y")
        with self.assertRaisesRegex(DocumentExtractionError, "上传超限") as error:
            await read_document_bytes(stream(first, b"yz", None), size_error="上传超限")
        self.assertEqual(error.exception.status, 413)


class MinerUDocumentTests(TestCase):
    def setUp(self):
        self.enterContext(patch("backend.rag.document_text.settings", replace(
            settings, document_parser="mineru", mineru_token="test-token",
        )))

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
