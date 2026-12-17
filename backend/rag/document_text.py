"""读取知识库上传内容，并从支持的文档格式提取正文。"""

import logging
import re
from collections.abc import AsyncIterable, Iterator
from functools import lru_cache
from io import BytesIO
from pathlib import Path, PurePath
from tempfile import TemporaryDirectory
from threading import Lock
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import httpx
from PIL import Image, ImageOps
from pypdf import PdfReader

from backend.config import settings

MAX_UPLOAD_FILE_BYTES = 2 * 1024 * 1024
MAX_EXTRACTED_TEXT_CHARS = 2 * 1024 * 1024
MAX_EXTRACTED_TEXT_UTF8_BYTES = 2 * 1024 * 1024
MAX_DOCX_XML_BYTES = 8 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_IMAGE_PIXELS = 12_000_000  # 图片允许的最大像素数量，即 1200 万像素。(Python 允许在数字中使用下划线，提高可读性。)
IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
LOCAL_FORMATS = {".docx", ".pdf", *IMAGE_FORMATS}
MINERU_ONLY_FORMATS = {".doc", ".ppt", ".pptx"}
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
OCR_LOCK = Lock()
logger = logging.getLogger(__name__)


class DocumentExtractionError(ValueError):
    def __init__(self, message: str, *, status: int = 422):
        super().__init__(message)
        self.status = status


async def read_document_bytes(stream: AsyncIterable[bytes], *, size_error: str) -> bytes:
    """按块读取原始上传文件，在累计字节数超过限制前拒绝请求。"""
    data = bytearray()
    async for chunk in stream:
        if len(data) + len(chunk) > MAX_UPLOAD_FILE_BYTES:
            raise DocumentExtractionError(size_error, status=413)
        data.extend(chunk)
    return bytes(data)


def read_index_text(
    file_name: str,               # 原始文件名称，用于判断文件格式。
    data: bytes,                  # 原始文件或已提取正文的字节数据。
    *,
    extracted_text: bool = False  # 是否已经完成文档正文提取。
) -> str:
    """
    读取待索引正文，保留原有文本规范与文档摘要的计算口径。

    职责：
    1. 判断输入内容是否需要进行文档格式解析。
    2. 按输入来源校验原始文件或已提取正文的字节数。
    3. 将字节数据解码为字符串，并进行基础文本清洗。
    4. 返回可供后续切分及摘要计算的正文。
    """
    # 1. 如果正文尚未提取，并且原始文件不是 Markdown 或 TXT，则调用专门的文档解析函数提取正文。
    # PurePath(file_name).suffix.lower(): 用于获取文件后缀，并转换为小写。
    if not extracted_text and PurePath(file_name).suffix.lower() not in (".md", ".txt"):
        return extract_document_text(file_name, data)

    # 2. 检查传入的字节数据是否为空。
    if not data:
        raise DocumentExtractionError("文本文件为空。")

    # 3. 解码前按输入来源检查字节数，保留原有的校验顺序。
    byte_limit = MAX_EXTRACTED_TEXT_UTF8_BYTES if extracted_text else MAX_UPLOAD_FILE_BYTES
    if len(data) > byte_limit:
        raise DocumentExtractionError("文本文件超过大小限制。", status=413)

    # 4. 将字节数据解码为字符串，并进行基础文本清洗。
    try:
        # 这一行可以拆成三个步骤：
        # 步骤一：text = data.decode(""utf-8-sig"")	将字节数据转换为字符串，并自动处理开头可能存在的 UTF-8 BOM
        # 步骤二：text = text.replace("\x00", "")   删除空字符 NULL
        # 步骤三：text = text.strip()   删除字符串首尾的空格、换行等空白字符
        text = data.decode("utf-8-sig").replace("\x00", "").strip()

    # 如果文件不符合 UTF-8 编码规范，则转换为用户可读的业务异常。
    except UnicodeDecodeError as exc:
        # 如果输入数据无法按照 UTF-8 进行解码，就捕获 UnicodeDecodeError。
        # raise 新异常 from 原异常：称为异常链。它既可以向用户提供容易理解的错误提示，又可以保留原始异常作为故障原因，方便开发人员调试。
        raise DocumentExtractionError(
            "文本编码无法识别，请使用 UTF-8 保存后再上传。"
        ) from exc

    # 5. 检查清洗后的正文是否为空。(因为文件不为空，并不代表存在有效正文。)
    if not text:
        raise DocumentExtractionError("文本文件为空。")

    # 6. 返回清洗后的文档正文。
    return text


class WordTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise DocumentExtractionError("Word 文档含有不支持的 XML 声明。")


def _word_paragraph(paragraph: ElementTree.Element, *, heading: bool = True) -> str:
    """保留段内换行和制表符，将 Word 内置标题样式映射为 Markdown。"""
    separators = {f"{WORD_NS}tab": "\t", f"{WORD_NS}br": "\n", f"{WORD_NS}cr": "\n"}
    parts = [(node.text or "") if node.tag == f"{WORD_NS}t" else separators.get(node.tag, "")
             for node in paragraph.iter()]
    text = "".join(parts)
    style = paragraph.find(f"{WORD_NS}pPr/{WORD_NS}pStyle")
    if heading and style is not None:
        level = re.fullmatch(r"Heading([1-6])", style.get(f"{WORD_NS}val", ""), re.IGNORECASE)
        if level and text.strip():
            # 只有明确标注的标题才参与父子切分，表格内的样式不改变章节层级。
            return f"{'#' * int(level[1])} {text}"
    return text


def _word_blocks(node: ElementTree.Element, *tags: str) -> Iterator[ElementTree.Element]:
    """依照文档顺序展开段落和表格，兼容内容控件等外层容器。"""
    for child in node:
        if child.tag in tags:
            yield child
        else:
            yield from _word_blocks(child, *tags)


def _word_table(table: ElementTree.Element) -> str:
    """按行输出表格，用制表符区分相邻单元格。"""
    rows = []
    for row in _word_blocks(table, f"{WORD_NS}tr"):
        cells = []
        for cell in _word_blocks(row, f"{WORD_NS}tc"):
            cells.append("\n".join(
                _word_paragraph(block, heading=False) if block.tag == f"{WORD_NS}p" else _word_table(block)
                for block in _word_blocks(cell, f"{WORD_NS}p", f"{WORD_NS}tbl")
            ))
        rows.append("\t".join(cells))
    if not rows:
        # 非标准的行容器仍保留可提取段落。
        return "\n".join(_word_paragraph(p, heading=False) for p in table.iter(f"{WORD_NS}p"))
    return "\n".join(rows)


def _word_text(data: bytes) -> str:
    """
    从 DOCX 文件中提取正文。

    职责：
    1. 将 DOCX 文件作为 ZIP 压缩包打开。
    2. 读取并校验 Word 正文 XML 文件的大小。
    3. 解析 XML，获取 Word 文档的正文节点。
    4. 按原始文档顺序提取段落和表格。
    5. 将提取结果组合为统一的正文字符串。
    """
    # 1. 将 DOCX 字节数据作为 ZIP 压缩包打开。
    # 为什么 DOCX 可以使用 ZipFile 打开？因为 .docx 本质上是一种包含 XML、图片及其他资源的 ZIP 压缩包。
    with ZipFile(BytesIO(data)) as archive:
        # 打开 DOCX 压缩包内部存放正文的 XML 文件。
        with archive.open("word/document.xml") as document:
            # 最多读取允许长度加 1 个字节，用于判断 XML 正文是否超过大小限制。
            xml = document.read(MAX_DOCX_XML_BYTES + 1)

    # 2. 校验解压后的 XML 正文大小，避免处理过大的 XML 数据。
    if len(xml) > MAX_DOCX_XML_BYTES:
        raise DocumentExtractionError(
            "Word 文档正文过大，请拆分后上传。"
        )

    # 3. 使用自定义 XML 树构建器解析 Word 正文，并查找包含实际正文内容的 body 节点。
    # 可以拆成以下三步：
    # 步骤一：parser = ElementTree.XMLParser(target=WordTreeBuilder())
    # 步骤二：root = ElementTree.fromstring(xml, parser=parser)
    # 步骤三：body = root.find(f"{WORD_NS}body")
    body = ElementTree.fromstring(
        xml,  # 待解析的 XML 字节数据。
        parser=ElementTree.XMLParser(
            target=WordTreeBuilder()  # 项目自定义的 XML 树构建器。
        )
    ).find(f"{WORD_NS}body")  # WORD_NS 是用于识别 Word XML 命名空间的常量。

    # 如果无法获取正文节点，则终止解析。
    if body is None:
        raise DocumentExtractionError("无法读取 Word 正文。")

    # 4. 按文档原始顺序遍历段落和表格，分别调用对应的提取函数，并通过换行符组合最终正文。
    return "\n".join(
        _word_paragraph(block)
        if block.tag == f"{WORD_NS}p"
        else _word_table(block)
        for block in _word_blocks(
            body,
            f"{WORD_NS}p",    # Word 段落节点。
            f"{WORD_NS}tbl"   # Word 表格节点。
        )
    )


def _open_pdf(data: bytes) -> PdfReader:
    """
    打开并校验 PDF 文件。

    职责：
    1. 检查文件是否包含 PDF 格式标识。
    2. 创建 PDF 阅读器对象。
    3. 检查 PDF 是否加密及页数是否超限。
    4. 返回通过校验的 PDF 阅读器对象。
    """
    # 1. 检查文件前 1024 个字节中是否包含 PDF 格式标识。(表示如果前 1024 个字节中没有找到 PDF 格式标识，就拒绝解析。)
    # b"%PDF-": 前面的 b 表示这是一个字节字符串，而不是普通的字符串。
    # PDF 文件通常包含这样的文件头: %PDF-1.7。因此，可以通过检查文件内容中是否存在 %PDF- 来进行初步的格式校验。
    if b"%PDF-" not in data[:1024]:
        # 需要注意，这只是初步检查，并不能证明整个 PDF 文件一定完整、合法。
        raise DocumentExtractionError("无法读取 PDF，请确认文件格式正确。")

    # 2. 将 PDF 字节数据包装成内存文件对象，并创建 PDF 阅读器。
    # PdfReader 负责读取 PDF 文件结构，使后续代码能够访问 PDF 页数、加密状态以及每一页的文字。
    reader = PdfReader(BytesIO(data))

    # 3. 检查 PDF 是否经过加密，如果已加密则拒绝解析。
    # is_encrypted 表示 PDF 是否经过加密。(如果已经加密，当前项目直接拒绝处理，而不是尝试破解密码或要求用户输入密码。)
    if reader.is_encrypted:
        raise DocumentExtractionError("PDF 已加密，请解除密码保护后上传。")

    # 4. 检查 PDF 页数是否超过系统允许的最大页数。
    # reader.pages 表示 PDF 的页面集合。len(reader.pages) 就是 PDF 的总页数。
    # 限制页数可以避免用户上传页数过多的 PDF，导致解析时间和资源消耗过大。
    if len(reader.pages) > MAX_PDF_PAGES:
        raise DocumentExtractionError(f"PDF 最多支持 {MAX_PDF_PAGES} 页，请拆分后上传。")

    # 5. 返回通过校验的 PDF 阅读器对象，供后续正文提取使用。
    return reader


def _pdf_text(data: bytes) -> str:
    """
    从 PDF 文件中提取各页面的文本内容。

    职责：
    1. 打开并校验 PDF 文件。
    2. 按页面顺序提取文字。
    3. 限制累计提取的正文长度。
    4. 跳过没有有效文字的页面。
    5. 将所有页面正文组合为统一的文本字符串。
    """
    # 1. 打开 PDF 文件并获取 PDF 阅读器对象。
    reader = _open_pdf(data)

    # 初始化页面正文列表及累计文本长度。(pages 保存每一页提取出的正文)
    pages, estimated_chars = [], 0

    # 2. 按原始页面顺序遍历 PDF。
    for page in reader.pages:
        # 提取当前页面的文字；没有文字时使用空字符串，并清除首尾空白字符。
        # page.extract_text() 负责提取当前 PDF 页面中的文字。or "" 用于处理没有返回有效文字的情况。
        text = (page.extract_text() or "").strip()

        # 保留逐页保守估算：每页预留两个换行符，空页和首个有效页也计入。
        # 最终只在有效页之间插入换行符，因此累计值可能大于拼接后的字符数。
        estimated_chars += len(text) + 2

        # 防止提取后的 PDF 正文超过系统长度限制。
        if estimated_chars > MAX_EXTRACTED_TEXT_CHARS:
            raise DocumentExtractionError(
                "PDF 正文过大，请拆分后上传。"
            )

        # 只保存包含有效文字的页面。
        if text:
            pages.append(text)

    # 3. 如果所有页面均没有可提取文字，则提示用户更换文件。
    if not pages:
        raise DocumentExtractionError(
            "PDF 没有可提取文字。请使用可选中文字的 PDF，或将扫描页转为图片后上传。"
        )

    # 4. 使用两个换行符连接各页面正文。
    return "\n\n".join(pages)


@lru_cache(maxsize=1)
def _ocr_engine():
    from rapidocr import RapidOCR

    return RapidOCR(params={
        "Det.model_type": "lite", "Rec.model_type": "lite", "Global.use_cls": False,
        "EngineConfig.onnxruntime.intra_op_num_threads": 2,
    })


def _validate_image(source: Image.Image) -> None:
    """
    校验图片是否符合系统要求。

    职责：
    1. 限制图片的总像素数量。
    2. 拒绝动态图片，仅允许静态图片。
    """
    # 如果图片总像素数量超过限制，或者图片属于动态图片，则拒绝解析。
    # 注意，像素数量和文件字节大小是两个不同的概念。一张压缩后只有几百 KB 的图片，解压后也可能包含非常多的像素，消耗大量内存。
    if source.width * source.height > MAX_IMAGE_PIXELS or getattr(source, "is_animated", False):
        # getattr 是 Python 的内置函数。基本语法：getattr(对象, 属性名称, 默认值)
        # 这里表示获取 source 对象的 is_animated 属性，如果该属性不存在，就返回 False。
        raise DocumentExtractionError("请选择不超过 1200 万像素的静态图片。")
    # -> None 是什么意思？
    # 表示该函数正常执行完成时，不返回有意义的数据。
    # 它的作用只是校验：
    # - 校验成功：正常结束。
    # - 校验失败：抛出异常。
    # 这种函数不需要返回 True，因为没有抛出异常就代表校验通过。


def _image_text(
    data: bytes,       # 原始图片的二进制数据。
    image_format: str  # 已校验的图片格式。
) -> str:
    """
    对图片进行预处理，并通过 OCR 提取文字。

    职责：
    1. 打开并校验原始图片。
    2. 修正图片方向并统一颜色模式。
    3. 将透明背景转换为白色背景。
    4. 将预处理后的图片编码为 PNG 字节数据。
    5. 在互斥锁保护下调用 OCR 引擎。
    6. 将识别结果组合为正文字符串。
    """
    # 1. 从内存中打开指定格式的图片。
    # 通过 Pillow 从内存中读取图片。formats=[image_format] 限定 Pillow 可以尝试使用的图片格式。
    with Image.open(
        BytesIO(data),
        formats=[image_format]
    ) as source:
        # 校验图片是否符合系统要求。
        _validate_image(source)

        # 根据 EXIF 方向信息修正图片方向，并统一转换为包含透明度通道的 RGBA 模式。
        # 手机拍照时，图片文件可能使用 EXIF 元数据记录拍摄方向，而原始像素本身没有被旋转到正确方向。exif_transpose() 根据这些方向信息修正图片。这样能够避免 OCR 接收到方向不正确的图片。
        image = ImageOps.exif_transpose(source).convert("RGBA")

    # 2. 创建与原始图片尺寸一致的白色背景。
    # 创建一个白色背景，将原始图片合成到这个背景上。(这种操作属于 OCR 前的图像预处理。)
    opaque = Image.new(
        "RGBA",      # 图片颜色模式。
        image.size,  # 图片宽度及高度。
        "white"      # 白色背景。
    )
    # 将原始图片合成到白色背景上，消除透明背景的影响。
    opaque.alpha_composite(image)

    # 3. 创建内存文件，用于保存预处理后的图片。
    prepared = BytesIO()
    # 转换为 RGB 模式，并将图片编码为 PNG 格式保存到内存。
    # 这里没有将图片写入本地磁盘。prepared.getvalue(): 用于获取内存文件中的完整二进制数据，供 OCR 引擎使用。
    opaque.convert("RGB").save(
        prepared,
        format="PNG"
    )

    # 4. 在 OCR 锁的保护下执行图片文字识别。
    try:
        # 这里的锁与之前学习的 PostgreSQL 行锁不同。(假设 OCR 引擎实例不适合同时被多个线程调用，就可以通过锁限制同一时间进入 OCR 处理代码的线程数量。)
        with OCR_LOCK:
            # 这个写法可以拆成：
            # engine = _ocr_engine()    第一对括号：获取 OCR 引擎对象。
            # result = engine(          第二对括号：调用这个可调用对象，执行文字识别。
            #     prepared.getvalue(),
            #     use_cls=False
            # )
            result = _ocr_engine()(
                prepared.getvalue(),  # 获取处理后的完整 PNG 字节数据。
                use_cls=False         # 关闭调用参数所对应的分类功能。
            )
    # 捕获 OCR 引擎初始化或文字识别过程中发生的异常。
    except Exception as exc:
        logger.exception("Knowledge-base image OCR failed")
        raise DocumentExtractionError(
            "图片识别服务暂不可用，请检查后端 OCR 依赖。",
            status=503
        ) from exc

    # 5. 使用换行符连接 OCR 识别出的所有文字片段。
    # 当识别结果为空时，使用空元组作为兜底。
    return "\n".join(result.txts or ())


def _mineru_markdown(
    extension: str,  # 已经过格式校验的文件后缀。
    data: bytes      # 原始文件的二进制数据。
) -> str:
    """
    使用 MinerU 云端解析服务提取文档正文。

    职责：
    1. 检查 MinerU Token 及 SDK 依赖。
    2. 对 PDF 和图片进行基础合法性校验。
    3. 将文件字节数据保存为临时文件。
    4. 调用 MinerU SDK 解析文档并获取 Markdown 正文。
    5. 统一处理认证、超时及解析异常。
    6. 释放连接并自动清理临时文件。
    """
    # 1. 检查是否配置 MinerU 服务所需的 Token。
    if not settings.mineru_token:
        raise DocumentExtractionError(
            "已启用 MinerU，请在后端配置 MINERU_TOKEN。",
            status=503
        )

    # 2. 在实际使用 MinerU 时才导入 SDK 及相关异常类型。
    try:
        # 这种方式称为延迟导入。
        # 项目同时支持本地解析和 MinerU 解析。如果用户只使用本地解析，就不一定需要加载 MinerU SDK。
        # 将导入放在函数内部，可以在真正使用 MinerU 时才检查和加载相应依赖。
        from mineru import MinerU
        from mineru.exceptions import (
            AuthError,                     # MinerU 认证异常。
            MinerUError,                   # MinerU SDK 异常。
            TimeoutError as MinerUTimeout  # MinerU 超时异常，使用别名避免名称冲突。
        )
    # 如果没有安装 MinerU SDK，则转换为用户可读的业务异常。
    # (补充)捕获导入异常，并转换为用户可读的业务异常。这里实际完成了三件事：
    # except ImportError: 捕获导入模块时发生的异常。
    # as exc: 将捕获到的原始异常对象赋值给变量 exc。
    # raise ... from exc：抛出新的业务异常，并明确记录原始异常是新异常产生的原因。这种操作称为异常转换（Exception Translation）。
    # 这样既能给用户提供容易理解的错误提示，又能通过异常链保留原始错误原因，方便开发人员排查问题。
    except ImportError as exc:
        # 需要注意，ImportError 不一定意味着 SDK 没有安装，也可能是 SDK 内部依赖缺失或者导入的成员不存在。因此这里的错误提示是项目对导入异常的统一处理。
        raise DocumentExtractionError(
            "MinerU SDK 未安装，请安装后端依赖。",
            status=503
        ) from exc

    # 3. 在上传云端之前，对 PDF 或图片进行基础校验。
    if extension == ".pdf":
        _open_pdf(data)  # 尝试打开并校验 PDF 文件。
    elif extension in IMAGE_FORMATS:
        # 对于图片，先将字节数据转换为类似文件的内存对象，再由 Pillow 打开并校验。
        with Image.open(
            BytesIO(data),                       # 将图片字节数据包装成内存文件对象。BytesIO 可以理解为存在于内存中的二进制文件。
            formats=[IMAGE_FORMATS[extension]]   # 限定允许识别的图片格式。
        ) as image:
            _validate_image(image)               # 校验图片是否符合系统要求。

    # 4. 创建临时目录，用于保存待上传至 MinerU 的原始文件。
    # 退出 with 上下文后，临时目录及其内部文件会自动清理。
    with TemporaryDirectory(prefix="rag-mineru-") as directory:
        # 使用固定文件名及已经校验的后缀，避免将用户的原始文件名称传递给云端服务。(/ 是 pathlib.Path 提供的路径拼接操作。)
        source = Path(directory) / f"document{extension}"

        # 将内存中的原始文件字节数据写入临时文件。
        # 为什么需要创建临时文件？因为当前代码使用的 MinerU SDK 调用方式接收的是本地文件路径：mineru.extract(str(source), timeout=90)
        # 而前端传给后端的是文件字节数据，所以这里需要完成一次转换。
        source.write_bytes(data)

        # 5. 创建 MinerU 客户端并执行文档解析。
        try:
            # 这里通过上下文管理器创建并管理 MinerU 客户端。
            with MinerU(settings.mineru_token) as mineru:
                # mineru.extract() 是真正执行文档解析的入口。
                result = mineru.extract(
                    str(source),  # 待解析的本地临时文件路径。
                    timeout=90    # 传入 SDK 的超时参数。
                )
        # Token 无效或已经过期。(后端 MinerU 凭据配置不可用)
        except AuthError:
            raise DocumentExtractionError(
                "MinerU Token 无效或已过期，请检查后端配置。",
                status=503
            ) from None # 抑制默认 Traceback 中原始异常上下文的展示。使用 from None 可以减少外部 SDK 异常详情出现在默认错误堆栈中的风险，但不代表原始异常对象被彻底销毁。
        # MinerU SDK 或 HTTP 请求发生超时。(等待解析超时、HTTP 请求超时)
        except (MinerUTimeout, httpx.TimeoutException):
            raise DocumentExtractionError(
                "等待 MinerU 解析超时，请稍后重试。",
                status=504
            ) from None
        # 统一处理其他 SDK、网络、数据格式及压缩包异常。(上游解析服务未返回可用结果)
        except (
            MinerUError,
            httpx.HTTPError,
            ValueError,
            KeyError,
            IndexError,
            BadZipFile
        ):
            raise DocumentExtractionError(
                "MinerU 解析服务未返回可用结果，请稍后重试。",
                status=502
            ) from None

    # 6. 检查 MinerU 是否成功完成文档解析。
    if result.state != "done":
        raise DocumentExtractionError(
            "MinerU 未能解析此文件，请检查文件内容或换用其他格式。"
        )

    # 7. 返回解析后的 Markdown 正文；没有正文时返回空字符串。
    return result.markdown or ""


def extract_document_text(
    file_name: str,  # 原始文件名称，用于判断文档格式。
    data: bytes      # 原始文件的二进制数据。
) -> str:
    """
    按文件格式提取正文，将错误转换为上传接口可以直接展示的消息。

    职责：
    1. 校验文件格式、文件内容及大小。
    2. 根据系统配置选择本地解析或 MinerU 云端解析。
    3. 根据文件格式调用对应的正文提取函数。
    4. 统一处理解析异常及正文清洗。
    5. 校验并返回可供后续索引处理的文档正文。
    """
    # 1. 获取文件后缀，并统一转换为小写。
    extension = PurePath(file_name).suffix.lower()

    # 检查文件格式是否属于系统支持的解析格式。
    # | 是 Python 集合的并集运算符。表示两种解析方式支持的文件格式的总集合。
    if extension not in LOCAL_FORMATS | MINERU_ONLY_FORMATS:
        raise DocumentExtractionError("此文件格式不支持提取。", status=415)  # 415 是 Unsupported Media Type，表示不支持的媒体类型。

    # 检查原始文件是否为空。
    if not data:
        raise DocumentExtractionError("文件内容为空。")

    # 检查原始文件大小是否超过系统限制。
    if len(data) > MAX_UPLOAD_FILE_BYTES:
        raise DocumentExtractionError(
            "文件超过 2 MB，请缩小后重试。",
            status=413
        )

    # 2. 获取系统配置的文档解析方式。
    parser = settings.document_parser

    # 校验解析器配置，仅允许 local 或 mineru。
    if parser not in ("local", "mineru"):
        raise DocumentExtractionError(
            "DOCUMENT_PARSER 仅支持 local 或 mineru。",
            status=503
        )

    # 如果文件格式只能通过 MinerU 解析，而当前使用本地解析器，则提前终止处理并提示用户调整解析方式。
    if parser == "local" and extension in MINERU_ONLY_FORMATS:
        raise DocumentExtractionError(
            "DOC、PPT 和 PPTX 文件需要启用 MinerU。",
            status=415
        )

    # 3. 根据解析器配置和文件格式选择对应的正文提取函数。
    try:
        if parser == "mineru":
            text = _mineru_markdown(extension, data)  # 调用 MinerU 提取 Markdown 正文。
        elif extension == ".docx":
            text = _word_text(data)                   # 使用本地方式提取 Word 正文。
        elif extension == ".pdf":
            text = _pdf_text(data)                    # 使用本地方式提取 PDF 正文。
        else:
            text = _image_text(
                data,
                IMAGE_FORMATS[extension]             # 根据后缀获取对应的图片格式。
            )

    # 已经转换为业务异常的错误，直接向上层抛出。
    # 表示如果下层已经抛出了项目定义的文档解析异常，就保留原异常，直接继续向上抛出。
    except DocumentExtractionError:
        raise

    # 将其他未知解析异常统一转换为用户可读的业务异常。
    # 表示如果出现其他类型的异常，例如文件损坏、解析库异常等，则统一包装成 DocumentExtractionError。(这里主要是为了给上层接口提供统一的异常类型。)
    except Exception as exc:
        raise DocumentExtractionError(
            "文件无法解析，请确认格式正确且文件未损坏。"
        ) from exc

    # 4. 清洗提取后的正文，删除空字符及首尾空白字符。
    text = text.replace("\x00", "").strip()

    # 检查解析结果是否包含可供入库的正文。
    if not text:
        raise DocumentExtractionError(
            "没有识别到可入库的文字，请换用清晰的图片或含正文的文档。"
        )

    # 5. 本地与 MinerU 解析均校验正文字符数，MinerU 另行校验 UTF-8 字节数。
    if len(text) > MAX_EXTRACTED_TEXT_CHARS or (
        parser == "mineru"
        and len(text.encode("utf-8")) > MAX_EXTRACTED_TEXT_UTF8_BYTES
    ):
        raise DocumentExtractionError("提取的正文过大，请拆分文件后上传。")

    # 6. 返回清洗及校验后的正文。
    return text
