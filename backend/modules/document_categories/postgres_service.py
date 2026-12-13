"""在 PostgreSQL 中维护分类和文档引用。"""
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.modules.documents.models import Document
from .defaults import CATEGORY_BY_TYPE, DEFAULT_KNOWLEDGE_BASE_TYPE
from .models import DocumentCategory
from .repository import CUSTOM_CATEGORY_PREFIX, CategoryConflict, CategoryNotFound
from .service import with_category_metadata


def category_response(category):
    return with_category_metadata(dict(category_id=category.id, knowledge_base_type=category.id,
                                       label=category.label, description=category.description))


async def list_active_categories(session):
    rows = await session.scalars(select(DocumentCategory).where(DocumentCategory.enabled.is_(True))
                                 .order_by(DocumentCategory.label_key, DocumentCategory.id))
    categories = {row.id: row for row in rows}
    builtin = [categories.pop(identity) for identity in CATEGORY_BY_TYPE if identity in categories]
    return [category_response(row) for row in (*builtin, *categories.values())]


async def lock_active_category(session, category_id):
    category = await session.get(DocumentCategory, category_id, with_for_update=True)
    if category is None or not category.enabled:
        raise CategoryNotFound('分类不存在或已删除。')
    return category


async def save_category(session, details, category_id=None):
    try:
        async with session.begin():
            if category_id is None:
                category = DocumentCategory(id=CUSTOM_CATEGORY_PREFIX + uuid4().hex)
                session.add(category)
            else:
                category = await lock_active_category(session, category_id)
            category.label = details.label
            category.label_key = details.label.casefold()
            category.description = details.description
            await session.flush()
            return category_response(category)
    except IntegrityError as error:
        if getattr(error.orig, 'sqlstate', None) == '23505':
            raise CategoryConflict('已有同名分类。') from None
        raise


async def delete_category(session, category_id):
    if category_id == DEFAULT_KNOWLEDGE_BASE_TYPE:
        raise CategoryConflict('默认兜底分类可以编辑，无法删除。')
    async with session.begin():
        # 上传在保存文档前共享锁定此分类。拿到排他锁后，再检查所有版本的引用。
        category = await lock_active_category(session, category_id)
        referenced = select(Document.id).where(Document.knowledge_base_type == category_id).exists()
        if await session.scalar(select(referenced)):
            raise CategoryConflict('仍有文档或历史版本使用此分类。请先删除相关版本，再删除分类。')
        if category_id in CATEGORY_BY_TYPE:
            category.enabled = False
        else:
            await session.delete(category)
