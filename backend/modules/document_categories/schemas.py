"""HTTP request and response models for document categories."""

from pydantic import BaseModel, ConfigDict, Field


class CategoryDetails(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    label: str = Field(min_length=1, max_length=48)
    description: str = Field(default="", max_length=200)


class KnowledgeBaseCategory(BaseModel):
    category_id: str
    label: str
    knowledge_base_type: str
    department: str | None = None
    description: str = ""
    builtin: bool = False


class KnowledgeBaseCategoryListResponse(BaseModel):
    categories: list[KnowledgeBaseCategory]
