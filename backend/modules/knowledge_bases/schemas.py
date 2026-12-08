from pydantic import BaseModel, ConfigDict, Field


class KnowledgeBaseDetails(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')

    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
