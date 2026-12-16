"""保留 Markdown 章节正文，生成附带章节上下文的检索子块。"""

from dataclasses import dataclass

from backend.rag.chunker import split_section, normalize_text, section_headings


CHILD_CHUNK_SIZE = 500
CHILD_CHUNK_OVERLAP = 50


@dataclass(frozen=True)
class SectionChunks:
    section_path: list[str]
    text: str
    children: list[str]


def split_parent_child_chunks(
    markdown: str  # 待切分的 Markdown 文档正文。
) -> list[SectionChunks]:
    """
    父子文档切分函数(核心重点)。

    职责：
    1. 对文档正文进行标准化处理，识别 Markdown 标题。
    2. 根据标题及章节边界划分父块，并维护完整标题路径。
    3. 对父块正文进行进一步切分，生成用于向量检索的子块。
    4. 为子块添加标题前缀，并控制子块的总长度。
    5. 对只有标题的特殊文档提供兜底切分方案。
    """
    # 1. 对原始 Markdown 正文进行标准化处理。
    text = normalize_text(markdown)
    # 识别文档中的标题，并转换为列表，方便后续遍历。
    headings = list(section_headings(text))
    # 如果标准化后的正文为空，则直接返回空列表。
    if not text.strip():
        return []

    # 2. 初始化父子切分需要使用的数据结构。
    sections = []             # 保存最终生成的父块及其子块。
    path: dict[int, str] = {} # 保存当前章节的标题层级及标题名称。
    start = 0                 # 记录当前待处理正文的起始位置。

    # 整个算法的设计思路：遇到下一个标题，意味着上一个章节正文结束了。先保存上一个章节，再更新到新章节。
    # 3. 遍历所有标题，并在末尾追加一个虚拟标题作为结束标记，确保最后一个真实标题之后的正文也能得到处理。
    # 最后追加的元组可以称为哨兵（Sentinel）或结束标记。
    # 为什么需要它？因为代码是通过遇到下一个标题来确定前一个章节正文的结束位置。最后一个章节之后没有真实标题，如果不额外添加结束标记，最后一段正文就可能被遗漏。
    for heading_start, heading_end, level, title in [
        *headings, (len(text), len(text), 0, "")
    ]:
        # 提取当前起始位置到下一个标题之间的正文，删除正文首尾的换行字符。(先处理上一节正文)
        # 特别注意：这里提取的是前一个标题对应的正文，而不是当前遍历到的标题对应的正文。
        # 当前正在遍历的标题是下一节的标题，但 path 中保存的仍然是上一节正文对应的标题路径。
        body = text[start:heading_start].strip("\n")

        # 仅对包含有效正文的章节进行父子切分。
        if body.strip():
            # 获取当前章节的完整标题路径。例如：["员工管理制度","休假管理", "年假规定"]
            names = list(path.values())
            # 将多级标题通过换行符连接，构造子块的标题前缀。
            prefix = "\n".join(names)

            # 4. 限制标题前缀的长度，为子块实际正文至少保留四分之三的长度预算。
            prefix_limit = CHILD_CHUNK_SIZE // 4 - 1  # 为什么还要减去 1？因为后面可能还会追加一个换行符。

            # 如果标题前缀过长，则保留末尾部分，并使用省略号标记前面被截断的标题内容。
            if len(prefix) > prefix_limit:
                prefix = "…" + prefix[-(prefix_limit - 1):]

            # 如果存在标题前缀，则追加换行符，将标题信息与子块正文分隔开。
            if prefix:
                prefix += "\n"

            # 5. 根据剩余长度预算对父块正文进行切分。
            # 子块总长度预算需要包含标题前缀。
            parts = split_section(
                body,                           # 当前父块的完整正文。
                CHILD_CHUNK_SIZE - len(prefix),  # 扣除标题后的正文长度预算。
                CHILD_CHUNK_OVERLAP              # 相邻正文子块的重叠长度。
            )

            # 保存完整标题路径、父块正文及添加标题前缀后的所有子块。
            sections.append(
                SectionChunks(
                    names,                         # 完整标题路径。
                    body,                          # 父块的完整正文。
                    [prefix + part for part in parts]  # 带标题前缀的子块列表。
                )
            )

        # 6. 更新当前标题路径。(处理完正文之后，才更新为当前标题路径。)
        # 保留比当前标题等级更高的祖先标题，移除旧的同级标题以及下级标题。
        path = {
            depth: name
            for depth, name in path.items()
            if depth < level  # 当遇到一个二级标题时，只保留等级小于 2 的标题，即一级标题。旧的二级、三级及更低层级标题全部删除。
        }

        # 将当前标题加入标题路径。
        path[level] = title

        # 将正文起始位置移动到当前标题结束的位置，下一轮从这里开始提取该标题对应的正文。
        start = heading_end

    # 7. 返回切分后的父块和子块。
    # 如果文档只有标题而没有独立的章节正文，则将完整文本作为父块，并对完整文本执行兜底切分。(只有标题时的兜底策略)
    return sections or [
        SectionChunks(
            [],
            text,
            split_section(  # 虽然没有独立的章节正文，但标题本身仍然具有一定的信息价值。因此，代码将完整文本作为父块，再进行普通的正文切分，避免把这样的文档错误判断为空文档。
                text,
                CHILD_CHUNK_SIZE,
                CHILD_CHUNK_OVERLAP
            )
        )
    ]