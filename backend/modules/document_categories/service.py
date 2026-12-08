"""Category policies shared by management, upload and retrieval."""

from typing import Any

from . import repository
from .defaults import CATEGORY_BY_TYPE, DEFAULT_KNOWLEDGE_BASE_TYPE


def _with_category_metadata(category: dict[str, Any]) -> dict[str, Any]:
    defaults = CATEGORY_BY_TYPE.get(category["category_id"])
    return dict(category, builtin=defaults is not None, department=defaults["department"] if defaults else None)


def list_knowledge_base_categories() -> list[dict[str, Any]]:
    categories = {row["category_id"]: row for row in repository.list_categories()}
    # 保留内置分类的原有顺序，再展示自定义分类。
    ordered = [categories.pop(category_id) for category_id in CATEGORY_BY_TYPE if category_id in categories]
    return [_with_category_metadata(category) for category in (*ordered, *categories.values())]


def save_document_category(label: str, description: str, category_id: str | None = None) -> dict[str, Any]:
    return _with_category_metadata(repository.save_category(label, description, category_id))


def remove_document_category(category_id: str) -> None:
    if category_id == DEFAULT_KNOWLEDGE_BASE_TYPE:
        raise repository.CategoryConflict("默认兜底分类可以编辑，无法删除。")
    repository.delete_category(category_id, keep_record=category_id in CATEGORY_BY_TYPE)


def normalize_knowledge_base_type(value: str | None, *, allow_none: bool = False) -> str | None:
    """Return a valid category ID, or the caller's chosen default for an empty filter."""
    normalized = str(value).strip().lower() if value is not None else ""
    if not normalized:
        return None if allow_none else DEFAULT_KNOWLEDGE_BASE_TYPE
    if normalized != DEFAULT_KNOWLEDGE_BASE_TYPE and not repository.active_category_exists(normalized):
        raise ValueError(f"知识库分类不存在或已删除：{value}。")
    return normalized


def get_department_for_knowledge_base_type(value: str | None) -> str | None:
    category_id = normalize_knowledge_base_type(value, allow_none=True)
    return CATEGORY_BY_TYPE.get(category_id or "", {}).get("department")
