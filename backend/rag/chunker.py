"""按章节和自然分隔符切分正文，保留原文顺序与块内排版。"""

import re
from collections.abc import Iterator


DEFAULT_CHUNK_SIZE = 360
DEFAULT_CHUNK_OVERLAP = 40
_MARKDOWN_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
_PLAIN_HEADING = re.compile(r"^(?:第[一二三四五六七八九十百千万\d]+[章节条]|\d+(?:\.\d+)+\s*[\u4e00-\u9fffA-Za-z])")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_PARAGRAPH_BREAK = re.compile(r"\n(?:[ \t]*\n)+")
_LINE_BREAK = re.compile(r"\n")
_SENTENCE_END = re.compile(r"[。！？；!?;]+|[.](?=\s)")
_CLAUSE_END = re.compile(r"[，、,：:]")
_SPACE = re.compile(r"[ \t]+")


def normalize_text(text: str) -> str:
    """统一换行符，保留代码缩进、空行和 Markdown 行尾空格。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def section_headings(text: str, *, include_plain: bool = False) -> Iterator[tuple[int, int, int, str]]:
    """按顺序返回标题起止坐标、层级和名称，跳过围栏内的示例代码。"""
    fence = ""
    start = 0
    for line in text.splitlines(keepends=True):
        end = start + len(line)
        content = line.rstrip("\n")
        marker = _FENCE.match(content)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        elif heading := _MARKDOWN_HEADING.match(content):
            title = re.sub(r"[ \t]+#+$", "", heading[2]).strip()
            if title:
                yield start, end, len(heading[1]), title
        elif include_plain and _PLAIN_HEADING.match(content):
            yield start, end, 1, content
        start = end


def split_section(text: str, size: int, overlap: int) -> list[str]:
    """在同一节内优先按段落、行和句子切分，重叠计入长度上限。"""
    chunks = []
    start = 0
    previous_end = 0
    while start < len(text):
        limit = min(start + size, len(text))
        end = limit
        if limit < len(text):
            # 跳过重叠区内的分隔符，保证下一块包含新的正文。
            search_from = max(start + size // 2, previous_end)
            for pattern in (_PARAGRAPH_BREAK, _LINE_BREAK, _SENTENCE_END, _CLAUSE_END, _SPACE):
                boundary = None
                for match in pattern.finditer(text, search_from, limit):
                    boundary = match
                if boundary and text[previous_end:boundary.end()].strip():
                    end = boundary.end()
                    break
        # 只裁掉块外的换行。代码缩进和 Markdown 硬换行用到的空格仍保留。
        part = text[start:end].strip("\n")
        if text[previous_end:end].strip():
            chunks.append(part)
        if end == len(text):
            break
        # 空行本身不充当重叠正文。
        body_end = start + len(text[start:end].rstrip("\n"))
        start = body_end - overlap if overlap and body_end - overlap > start else end
        previous_end = end
    return chunks


def split_long_paragraph(paragraph: str, chunk_size: int) -> list[str]:
    """切开超长段落，评估脚本也使用这条无重叠切分路径。"""
    if chunk_size <= 0:
        raise ValueError("切分长度必须为正数")
    return split_section(paragraph, chunk_size, 0)


def split_text_into_chunks(
    text: str,                                # 待切分的完整文档正文。
    chunk_size: int = DEFAULT_CHUNK_SIZE,     # 单个 Chunk 的默认长度预算。
    overlap: int = DEFAULT_CHUNK_OVERLAP,     # 相邻 Chunk 的默认重叠长度。
) -> list[str]:
    """
    普通文档切分函数（平铺切分）。

    职责：
    1. 校验 Chunk 长度和重叠长度配置是否合法。
    2. 对文档正文进行标准化处理。
    3. 根据章节边界分别对正文进行切分。
    4. 在不同章节之间重新计算重叠，避免 Chunk 跨章节混合。
    5. 返回所有切分完成的 Chunk 正文列表。
    """
    # 1. 校验切分长度和重叠长度是否合法。
    # 切分长度必须大于 0，重叠长度必须大于等于 0 且小于切分长度。
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError("切分长度必须为正数，重叠必须小于切分长度且不能为负数")

    # 2. 对原始正文进行标准化处理。
    text = normalize_text(text)

    # 初始化切分结果列表及正文起始位置。
    chunks = []  # 保存最终生成的所有 Chunk。
    start = 0    # 记录当前待切分章节的起始位置。

    # 3. 遍历识别到的章节标题，仅使用标题起始位置。
    # include_plain=True 表示同时启用普通文本标题识别模式。
    for heading_start, _, _, _ in section_headings(
        text,
        include_plain=True   # 从参数名称来看，是启用普通文本标题的识别。
    ):
        # 按章节独立切分
        # 提取当前章节之前尚未处理的正文，并执行独立切分。将本次生成的所有 Chunk 合并到最终结果列表。
        # 这里需要掌握的核心业务逻辑是：每遇到一个章节标题，就对前一个章节进行独立切分，而不是直接对整篇文档执行连续滑动窗口。
        chunks.extend(
            split_section(
                text[start:heading_start],
                chunk_size,
                overlap
            )
        )

        # 将起始位置更新为当前标题的开始位置，使当前标题能够作为下一章节正文的一部分参与切分。
        start = heading_start

    # 4. 对最后一个标题之后的剩余文本进行切分，避免最后一个章节的正文被遗漏。
    chunks.extend(
        split_section(
            text[start:],
            chunk_size,
            overlap
        )
    )

    # 5. 返回所有普通 Chunk 的正文列表。
    return chunks
