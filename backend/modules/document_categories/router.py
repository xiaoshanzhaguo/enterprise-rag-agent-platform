"""接收请求、检查权限、把业务错误转成 HTTP 响应。"""

from fastapi import APIRouter, Depends, HTTPException

from backend.api.workspace_auth import require_module

from . import service
from .repository import CategoryConflict, CategoryNotFound
from .schemas import CategoryDetails, KnowledgeBaseCategory, KnowledgeBaseCategoryListResponse

router = APIRouter(prefix="/knowledge_base_categories", tags=["文档分类"])


@router.get("", response_model=KnowledgeBaseCategoryListResponse, dependencies=[Depends(require_module("chat", "knowledge"))])
def knowledge_base_categories():
    return {"categories": service.list_knowledge_base_categories()}


def _save(details: CategoryDetails, category_id: str | None = None):
    try:
        return service.save_document_category(details.label, details.description, category_id)
    except CategoryConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except CategoryNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("", status_code=201, response_model=KnowledgeBaseCategory, dependencies=[Depends(require_module("knowledge"))])
def create_category(details: CategoryDetails):
    return _save(details)


@router.patch("/{category_id}", response_model=KnowledgeBaseCategory, dependencies=[Depends(require_module("knowledge"))])
def edit_category(category_id: str, details: CategoryDetails):
    return _save(details, category_id)


# require_module("knowledge") 根据函数命名及使用方式判断，它用于构造知识库模块的权限检查依赖。
# Depends() 告诉 FastAPI：执行接口函数之前，需要先执行并解析指定的依赖。
# 当接口只需要执行某个依赖，而不需要在接口函数内部使用它的返回值时，可以将依赖写在路由装饰器的 dependencies 参数中。
# 笔记版： FastAPI 的 Depends 用于声明接口所依赖的功能，例如身份认证、权限校验、数据库连接等，从而复用公共逻辑，避免在每个接口中重复实现。
@router.delete("/{category_id}", dependencies=[Depends(require_module("knowledge"))])
def remove_category(category_id: str):
    try:
        service.remove_document_category(category_id)
    # 简单来讲：捕获指定类型的异常，并赋值给 exc
    except CategoryConflict as exc:
        # 假设用户尝试删除默认分类，Service 会执行：
        # 这个异常会向上传递，最终被 Router 捕获。
        # 简单来讲：捕获指定类型的异常，并赋值给 exc
        raise HTTPException(409, str(exc)) from exc # 这里将业务异常转换成 FastAPI 能够处理的 HTTP 异常。409：HTTP 状态码，表示请求与当前资源状态或业务规则发生冲突。
        # from exc是什么意思？这是 Python 的显式异常链（Exception Chaining）。它表示当前的 HTTPException 是由原来的 CategoryConflict 异常引起的。这样在查看异常堆栈时，可以保留原始异常与新异常之间的因果关系，便于调试和排查问题。它并不会自动将完整异常堆栈发送给前端。
    except CategoryNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    # 如果 Service 层和 Repository 层都正常执行，没有抛出异常，并且数据库事务成功提交，就会执行到这里，向前端返回删除成功的结果。
    return {"deleted": True}

# 这种分层设计的好处是：Service 和 Repository 不需要关心 HTTP 状态码，只需要表达业务错误，由 Router 负责将业务异常转换为 HTTP 响应。
