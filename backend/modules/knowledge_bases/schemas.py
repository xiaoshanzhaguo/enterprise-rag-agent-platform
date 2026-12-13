from pydantic import BaseModel, ConfigDict, Field


class KnowledgeBaseDetails(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')

    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)


class CreateKnowledgeBase(KnowledgeBaseDetails):
    # 兼容现有页面的请求体，操作权限由登录账号决定。
    user_role: str | None = None
