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
    """
    对文档正文进行标准化处理。

    职责：
    1. 统一不同操作系统使用的换行符。(所有换行符被统一成 \n，方便后续使用正则表达式和字符串位置识别文档结构。)
    2. 删除正文首尾多余的换行符。
    3. 保留代码缩进、内部空行及 Markdown 行尾空格。
    """
    return (
        text.replace("\r\n", "\n")  # 将 Windows 换行符转换为统一换行符。
            .replace("\r", "\n")   # 将单独的回车符转换为换行符。
            .strip("\n")          # 仅删除正文首尾的换行符。
    )


def section_headings(
    text: str,                    # 已标准化的文档正文。
    *,
    include_plain: bool = False   # 是否同时识别普通文本形式的标题。
) -> Iterator[tuple[int, int, int, str]]:
    """
    按文档顺序识别章节标题。

    职责：
    1. 逐行扫描文档并维护字符位置。
    2. 识别 Markdown 代码围栏，跳过围栏中的示例代码。
    3. 识别 Markdown 标题及其层级。
    4. 根据配置识别普通文本形式的标题。
    5. 返回标题起止位置、标题层级及标题名称。

    返回值:
    -> Iterator[tuple[int, int, int, str]] 表示该函数返回一个迭代器，每次迭代得到一个包含四个元素的元组。
    (
        heading_start,
        heading_end,
        level,
        title
    )
    """
    # 1. 初始化代码围栏状态及当前行起始位置。
    fence = ""  # 当前代码围栏的标记，空字符串表示不在代码围栏内。
    start = 0   # 当前行在完整文档中的起始字符位置。

    # 2. 按行遍历文档，并保留每行末尾的换行符，以便准确计算标题在原始文本中的起止位置。
    # 为什么要保留换行符？因为后续需要计算每一行在原文中的字符位置。如果换行符提前丢失，累计计算的字符位置就会发生偏差。
    for line in text.splitlines(keepends=True):
        end = start + len(line)       # 计算当前行结束位置，不包含该位置的字符。
        content = line.rstrip("\n")   # 去除行尾换行符，方便进行正则匹配。

        # 检查当前行是否匹配 Markdown 代码围栏标记。
        marker = _FENCE.match(content)

        # 3. 如果当前处于代码围栏内部，只判断当前行是否为对应的结束围栏，不识别标题。
        if fence:
            # 当 fence = "```"时，表示当前由三个反引号开启的代码围栏内。下面三个条件需要同时满足：
            # marker: 当前行匹配代码围栏规则
            # marker[1].startswith(fence): 结束围栏与开始围栏兼容
            # not marker[2].strip()：围栏后面没有其他非空白内容
            # 全部满足后：fence = ""，表示代码块已经结束。
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""  # 匹配有效的结束围栏，恢复正常标题识别状态。

        # 如果当前不在围栏内，但匹配到代码围栏标记，则进入代码围栏状态。
        elif marker:
            fence = marker[1]

        # 4. 当前行不属于代码围栏时，尝试识别 Markdown 标题。
        # 这里使用的是海象运算符 :=，它可以在判断条件的同时完成变量的赋值。相当于：
        # heading = _MARKDOWN_HEADING.match(content)
        # if heading:
        # ...
        # 这样不需要重复执行正则匹配。
        elif heading := _MARKDOWN_HEADING.match(content):
            # 删除 Markdown 标题末尾的闭合井号及首尾空白字符。
            title = re.sub(r"[ \t]+#+$", "", heading[2]).strip()

            # 只返回包含有效标题名称的匹配结果。
            if title:
                yield (
                    start,            # 标题在完整文档中的起始字符位置。
                    end,              # 标题所在行结束后的字符位置。
                    len(heading[1]),  # 根据标题井号数量计算标题层级。
                    title             # 清洗后的标题名称。
                )

        # 5. 如果启用了普通文本标题识别，并且当前行符合相应规则，则将其作为一级标题返回。
        elif include_plain and _PLAIN_HEADING.match(content):
            yield start, end, 1, content

        # 6. 更新下一行的起始字符位置。
        # 当前行处理完毕后，下一行的起始位置就是当前行的结束位置。因此，整个函数可以按照文档顺序准确记录所有标题的位置。
        start = end


def split_section(
    text: str,    # 当前章节中待切分的完整正文。
    size: int,    # 单个 Chunk 允许的最大字符长度，包含重叠部分。
    overlap: int  # 相邻 Chunk 之间期望保留的重叠字符数量。
) -> list[str]:
    """
    对同一章节内的正文进行切分。

    职责：
    1. 根据最大长度确定当前 Chunk 的切分范围。
    2. 优先选择段落、行、句子等自然语言边界。
    3. 避免在已经处理过的重叠区域内选择切分边界。
    4. 保留相邻 Chunk 的部分正文作为重叠上下文。
    5. 避免生成空白 Chunk 或只包含重复内容的 Chunk。
    """
    # 1. 初始化切分结果及位置标记。
    chunks = []       # 保存最终生成的所有 Chunk。
    start = 0         # 当前 Chunk 在原文中的起始位置。(当前 Chunk 从哪里开始)
    previous_end = 0  # 上一个已处理片段的结束位置。(上一个已处理片段结束在哪里)

    # 2. 只要还有未处理的文本，就继续生成 Chunk。(只要当前起始位置还没有到达全文末尾，就继续切分。)
    while start < len(text):
        # 根据 Chunk 最大长度和全文长度，确定当前切分范围的右边界。(当前 Chunk 最远可以切到哪里，最大允许边界。)
        limit = min(start + size, len(text))

        # 默认使用最大长度边界；找不到合适分隔符时进行硬切分。(当前 Chunk 最终实际切到哪里，经过自然语言边界之后选择的实际边界。)
        end = limit

        # 3. 当前切分范围尚未到达文档末尾时，尝试寻找更合适的自然语言切分边界。
        if limit < len(text):
            # 从当前 Chunk 后半部分开始寻找分隔符，同时跳过已经处理过的重叠区域。
            # 第一个约束：start + size // 2 -> 表示从当前 Chunk 长度预算的中间的位置开始寻找边界。(为什么不从 0 开始？因为如果前面很早就出现一个段落分隔符，而算法直接选择它，可能会生成过短的 Chunk。从后半部分寻找边界，可以在保留自然语言结构的同时，尽量充分利用 Chunk 长度预算。)
            # 第二个约束：previous_end -> 表示上一个片段的结束位置。如果当前 Chunk 包含较长的重叠内容，就需要避免在已经处理过的区域内再次选择切分边界。
            # 因此使用：max(后半部分起点, 上一次处理结束位置)，取两者中更靠后的位置。
            search_from = max(start + size // 2, previous_end)

            # 按照优先级依次尝试不同的自然语言分隔符。
            # 这是一种基于自然语言边界优先级的切分策略。它与递归字符切分的设计思想相似，但当前代码并没有递归调用，而是在一个滑动窗口中按照优先级寻找切分边界。
            for pattern in (
                _PARAGRAPH_BREAK,  # 段落分隔符，优先级最高。
                _LINE_BREAK,       # 换行分隔符。
                _SENTENCE_END,     # 句子结束标记。
                _CLAUSE_END,       # 分句结束标记。
                _SPACE             # 空格分隔符。
            ):
                # 初始化当前分隔符类型的候选边界。
                boundary = None

                # 在允许的搜索范围内查找所有匹配，保留当前位置最靠后的分隔符。(因为在已经确定分隔符优先级之后，选择最靠后的有效边界，可以让当前 Chunk 尽可能接近长度上限，减少过度碎片化。)
                for match in pattern.finditer(
                    text,
                    search_from,
                    limit
                ):
                    boundary = match

                # 如果找到有效边界，且该边界之前包含新的非空白正文，就使用该分隔符的结束位置作为 Chunk 的实际结束位置。
                # boundary: 表示找到了对应类型的分隔符。
                # text[previous_end:boundary.end()].strip(): 用于确认上一个片段结束之后，到当前边界之间，确实存在新的非空白正文。
                if boundary and text[previous_end:boundary.end()].strip():
                    # 满足条件后，确定最终切分位置。
                    end = boundary.end()
                    # 停止寻找其他低优先级分隔符。所以，如果找到了合适的段落边界，就不会再检查句子边界，即使某个句子边界更加靠近长度上限。
                    break

        # 4. 提取当前 Chunk 正文，仅删除首尾换行符，保留代码缩进和 Markdown 硬换行所需的空格。
        part = text[start:end].strip("\n")

        # 只有当前切分范围包含新的有效正文时，才保存该 Chunk，避免生成只包含重叠内容或空白字符的片段。
        # previous_end 是防止重复切分的重要位置标记。
        if text[previous_end:end].strip():
            chunks.append(part)

        # 5. 如果已经处理到全文末尾，则结束切分。(否则，即使设置了重叠长度，也可能继续产生只有重复内容的 Chunk。)
        if end == len(text):
            break

        # 6. 计算当前 Chunk 去除末尾换行符后的正文结束位置，避免使用空白换行符占用重叠正文的长度预算。(当前片段去掉末尾换行符后的结束位置)
        body_end = start + len(text[start:end].rstrip("\n"))

        # 如果能够安全地向前推进，则保留指定长度的正文重叠；否则直接从当前 Chunk 的结束位置开始，避免无限循环。
        # 为什么需要 body_end - overlap > start?
        # 假设当前起始位置为：start = 200, 由于某些原因，当前 Chunk 实际很短，body_end = 250 overlap = 80
        # 如果直接计算 start = 250 - 80 = 170，新的起始位置反而比原来的200更靠前，这会导致算法重复处理已有内容，甚至陷入无限循环。因此，需要判断新位置是否能够真正向前推进。
        start = (
            body_end - overlap
            if overlap and body_end - overlap > start
            else end
        )

        # 7. 记录当前已处理范围的结束位置，下一轮用它区分重叠区域与新的正文。
        previous_end = end

    # 8. 返回切分完成的所有 Chunk。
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
    # 需要注意，_ 并不是 Python 的特殊占位符语法，它本质上仍然是一个普通变量名。这里只是一种表示“不关心该值”的编程惯例。
    for heading_start, _, _, _ in section_headings(
        text,
        include_plain=True   # 从参数名称来看，是启用普通文本标题的识别。
    ):
        # 按章节独立切分
        # 提取当前章节之前尚未处理的正文，并执行独立切分。将本次生成的所有 Chunk 合并到最终结果列表。
        # 这里需要掌握的核心业务逻辑是：每遇到一个章节标题，就对前一个章节进行独立切分，而不是直接对整篇文档执行连续滑动窗口。(各章节独立执行滑动窗口切分，重叠范围仅限当前章节内部，不跨越章节边界。)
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
