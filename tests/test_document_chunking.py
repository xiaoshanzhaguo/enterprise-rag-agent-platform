"""覆盖切分边界、文档结构和父子块关联。"""

from unittest import TestCase

from backend.rag.chunker import split_text_into_chunks
from backend.rag.parent_child_chunker import CHILD_CHUNK_SIZE, split_parent_child_chunks


class DocumentChunkingTests(TestCase):
    def test_overlap_is_bounded_and_each_chunk_adds_new_text(self):
        source = "\n\n".join(char * 35 for char in "ABC")
        chunks = split_text_into_chunks(source, 60, 10)
        self.assertEqual(chunks, ["A" * 35, "A" * 10 + "\n\n" + "B" * 35, "B" * 10 + "\n\n" + "C" * 35])
        self.assertTrue(all(len(chunk) <= 60 for chunk in chunks))

    def test_plain_sections_do_not_overlap_and_chinese_sentences_stay_together(self):
        chunks = split_text_into_chunks("第一章 申请\r\n旧内容。\r\n第二章 审核\r\n新内容。", 24, 8)
        self.assertEqual(chunks, ["第一章 申请\n旧内容。", "第二章 审核\n新内容。"])
        self.assertEqual(split_text_into_chunks("申请需提交单据。审核通过登记。", 10, 0),
                         ["申请需提交单据。", "审核通过登记。"])

    def test_continuous_text_and_invalid_settings(self):
        source = "无标点内容" * 30
        chunks = split_text_into_chunks(source, 17, 0)
        self.assertEqual("".join(chunks), source)
        self.assertTrue(all(len(chunk) <= 17 for chunk in chunks))
        for size, overlap in [(0, 0), (20, -1), (20, 20)]:
            with self.subTest(size=size, overlap=overlap), self.assertRaises(ValueError):
                split_text_into_chunks(source, size, overlap)

    def test_fenced_examples_and_markdown_whitespace_are_preserved(self):
        example = "~~~python\n    command()  \n\n\n# 示例内的标题\n~~~"
        source = f"# 操作手册\n## 示例\n{example}\n## 表格\n| 项目 | 金额 |\n| --- | --- |\n| 差旅 | 300 |"
        chunks = split_text_into_chunks(source)
        self.assertIn("## 示例\n" + example, chunks)
        self.assertIn("| 差旅 | 300 |", chunks[-1])
        sections = split_parent_child_chunks(source)
        self.assertEqual([section.section_path for section in sections], [["操作手册", "示例"], ["操作手册", "表格"]])
        self.assertEqual(sections[0].text, example)

    def test_parent_keeps_full_path_and_child_size_includes_prefix(self):
        title = "标题" * 300
        source = f"# {title}\n## 报销\n" + "必须提供电子发票。" * 150
        section, = split_parent_child_chunks(source)
        self.assertEqual(section.section_path, [title, "报销"])
        self.assertGreater(len(section.children), 1)
        self.assertTrue(all(len(child) <= CHILD_CHUNK_SIZE for child in section.children))
        self.assertEqual(split_parent_child_chunks("# 只有标题")[0].text, "# 只有标题")
        self.assertEqual(split_parent_child_chunks("\n \n"), [])
