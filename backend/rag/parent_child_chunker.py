"""按 Markdown 章节保留父块，按正文片段生成可独立检索的子块。"""
from dataclasses import dataclass

from backend.rag.chunker import normalize_text


@dataclass(frozen=True)
class SectionChunks:
    section_path: list[str]  # 标题路径
    text: str                # 整节正文
    children: list[str]      # 带标题路径的小段，每段单独生成向量


def split_parent_child_chunks(markdown: str) -> list[SectionChunks]:
    """沿用安心保的标题切分和子块参数，子块正文带完整章节路径。"""
    from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

    # 1. 按一级到四级标题切分章节，标题保存在 metadata，正文中移除标题行。
    sections = MarkdownHeaderTextSplitter(
        headers_to_split_on=[("#" * level, f"h{level}") for level in range(1, 5)],
        strip_headers=True,
    ).split_text(normalize_text(markdown))
    # 2. 每节内再切子块。优先在段落和标点处切，最后的空字符串用于逐字符兜底。
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=500, chunk_overlap=50,
        separators=["\n\n", "\n", "。", "；", ";", "，", ",", ""],
        keep_separator="end",
    )
    result = []
    for section in sections:
        # 3. 按标题级别取出路径，例如「差旅制度 → 打车报销」，用整节正文作为父块。
        path = [section.metadata[f"h{level}"] for level in range(1, 5) if f"h{level}" in section.metadata]
        text = section.page_content.strip()
        if text:
            # 4. 把路径拼到每个子块开头，让单独检索到的小段也带着章节主题。
            prefix = "\n".join(path) + "\n" if path else ""
            children = [prefix + child for child in splitter.split_text(text)]
            result.append(SectionChunks(section_path=path, text=text, children=children))
    return result
