"""Stable IDs and seed values for built-in categories."""

from typing import Any

DEFAULT_KNOWLEDGE_BASE_TYPE = "general"

# category_id 也是当前检索过滤使用的 knowledge_base_type。
KNOWLEDGE_BASE_CATEGORIES: list[dict[str, Any]] = [
    {
        "category_id": "hr",
        "label": "HR",
        "knowledge_base_type": "hr",
        "department": "HR",
        "description": "人力资源制度、考勤、请假、入职等文档",
    },
    {
        "category_id": "finance",
        "label": "财务",
        "knowledge_base_type": "finance",
        "department": "财务",
        "description": "报销、发票、差旅、付款等财务流程文档",
    },
    {
        "category_id": "it",
        "label": "IT",
        "knowledge_base_type": "it",
        "department": "IT",
        "description": "VPN、GitLab、账号权限、设备和网络支持文档",
    },
    {
        "category_id": "product",
        "label": "产品",
        "knowledge_base_type": "product",
        "department": "产品",
        "description": "产品 FAQ、版本发布、功能说明和客户反馈文档",
    },
    {
        "category_id": "general",
        "label": "通用",
        "knowledge_base_type": "general",
        "department": None,
        "description": "适用于跨部门或尚无专用分类的文档",
    },
]

CATEGORY_BY_TYPE = {
    category["knowledge_base_type"]: category
    for category in KNOWLEDGE_BASE_CATEGORIES
}
