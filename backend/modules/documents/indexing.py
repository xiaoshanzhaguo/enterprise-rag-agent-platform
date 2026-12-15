"""先持久化文档版本和稳定 Chunk，再执行外部向量写入。"""
from dataclasses import asdict
from datetime import UTC, datetime
import hashlib
import json
import logging
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased
from starlette.concurrency import run_in_threadpool

from backend.modules.conversations.models import Conversation
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.rag.chunker import split_text_into_chunks
from backend.rag.document_text import read_index_text
from backend.rag.milvus_adapter import ChunkVector
from backend.rag.parent_child_chunker import split_parent_child_chunks
from .models import Chunk, Document, IndexTask, LogicalDocument, ParentChunk
from .service import VersionConflict, _lock_version

logger = logging.getLogger(__name__)


def timestamp():
    return datetime.now(UTC).isoformat(timespec='seconds')


def _json(value):
    """
    将数据转换为格式统一、稳定且紧凑的 JSON 字符串。

    职责：
    1. 统一字典字段的排列顺序。
    2. 保留中文等非 ASCII 字符。
    3. 删除不必要的 JSON 格式空格。
    4. 为后续哈希摘要计算提供稳定的字符串表示。
    """
    return json.dumps(  # 将 Python 对象转换为 JSON 字符串。
        value,                  # 待进行 JSON 序列化的数据。
        sort_keys=True,         # 按字典键排序，统一字段排列顺序。
        ensure_ascii=False,      # 直接保留中文等非 ASCII 字符。
        separators=(',', ':')   # 使用紧凑分隔符，去除多余格式空格。第一个是多个元素之间的分隔符，第二个是字典键和值之间的分隔符。
    )


def _digest(value):
    """
    计算字符串的 SHA-256 哈希摘要。

    职责：将文本或配置字符串转换为固定长度的数字指纹，
    用于内容查重及数据一致性校验。
    """
    # 将字符串编码为字节数据，计算 SHA-256 哈希值，最后转换为便于保存和比较的十六进制字符串。分为三步:
    # 1. value.encode()，将字符串转换为字节数据，因为 hashlib.sha256() 接收的是字节类型的数据。
    # 2. hashlib.sha256(data)，使用 SHA-256 哈希算法计算内容的数字指纹。
    # 3. .hexdigest()，将哈希结果转换成长度为 64 个字符的十六进制字符串。
    return hashlib.sha256(value.encode()).hexdigest()


def _index_target(store) -> str:
    """
    生成当前向量索引目标的配置快照。

    职责：记录向量索引使用的配置、Collection 和距离度量方式，并将其转换为 JSON 字符串，用于任务复用及索引一致性校验。
    """
    return _json(
        dict(
            profile=asdict(store.profile),  # 将索引配置对象转换为字典。(asdict() 是 Python dataclasses 模块中的函数，用于将 dataclass 实例转换成字典。)
            collection=store.collection,    # 当前使用的 Milvus Collection 名称。(Collection 可以粗略理解为向量数据库中存放向量及相关元数据的一张逻辑表。)
            metric='L2'                     # 记录索引使用的 L2 距离(欧式距离)度量方式。(需要注意，这里只是将 L2 写入索引配置描述，并没有直接修改 Milvus 的索引配置。)
        )
    )


def _prepare_text(
    filename: str,        # 原始文件名称。
    content: bytes,       # 待处理的文档字节数据。
    extracted_text: bool, # 是否已经完成文档正文提取。
    parent_child: bool    # 是否启用父子文档切分策略。
):
    """
    在线程池中完成文档解析和切分。

    职责：
    1. 获取文档正文。
    2. 根据配置选择普通切分或父子文档切分。
    3. 统一切分结果的数据结构，方便后续保存 Chunk。
    4. 保留切分前的正文，用于计算内容摘要及版本去重。
    """
    # 1. 读取文档正文，根据 extracted_text 判断是否需要解析原始文件。
    # 这个函数负责将输入内容统一转换成正文字符串。
    text = read_index_text(
        filename,
        content,
        extracted_text=extracted_text
    )

    # 2. 如果启用父子文档切分，则生成包含父块及其子块的章节数据；否则使用空列表，表示不存在父块。
    sections = split_parent_child_chunks(text) if parent_child else []

    # 3. 根据切分策略，统一构造 (父块编号, 子块正文) 格式的片段列表。
    if parent_child:
        # 从 1 开始为父块编号，并遍历每个父块下的所有子块，将每个子块与所属父块的编号建立关联。
        parts = [
            (position, child)  # parts = []、parts.append((position, child))
            for position, section in enumerate(sections, 1)  # 外循环
            for child in section.children
        ]
    else:
        # 使用普通文档切分策略。
        # 普通 Chunk 不属于任何父块，因此父块编号设置为 None。
        parts = [
            (None, part)
            for part in split_text_into_chunks(text)
        ]

    # 4. 如果没有生成任何可索引片段，则抛出异常，终止文档入库。
    if not parts:
        raise ValueError('文档没有可索引的正文')

    # 5. 返回完整正文(用于计算哈希摘要及版本查重)、父块及其子块的结构化数据 以及 统一格式的待索引片段列表。
    return text, sections, parts


def _chunk_manifest(chunks: list[Chunk]) -> str:
    """
    生成索引任务的 Chunk 输入清单。

    职责：
    1. 记录每个待索引 Chunk 的唯一 ID 和正文摘要。
    2. 父子文档模式下，额外记录子块所属的父块编号。
    3. 将输入清单转换为 JSON 字符串，用于索引输入一致性校验。
    4. 保持普通切分任务与历史摘要格式的兼容性。
    """
    # 1. 创建用于保存所有 Chunk 输入信息的列表。
    entries = []

    # 2. 遍历待索引的所有 Chunk。
    for chunk in chunks:
        # 保存 Chunk 的唯一 ID 和正文 SHA-256 摘要。(由于前面已经执行：await session.flush(), 因此，此时每个 Chunk 已经具有数据库分配的 ID。)
        # 通过摘要识别正文内容是否发生变化，无需重复保存完整正文。(这里保存 ID 是为了确定索引对象，保存摘要是为了确定其正文内容。)
        entry = dict(
            id=chunk.id,                       # Chunk 的数据库主键。
            sha256=_digest(chunk.chunk_text)   # Chunk 正文的 SHA-256 摘要。
        )

        # 3. 如果当前 Chunk 属于父子文档切分模式，则额外记录它所属的父块编号，用于校验父子关联关系。
        if chunk.parent_chunk_index is not None:
            entry['parent_chunk_index'] = chunk.parent_chunk_index

        # 将当前 Chunk 的输入信息加入清单。
        entries.append(entry)

    # 4. 将完整的 Chunk 输入清单转换为 JSON 字符串。
    return _json(entries)


async def stage_version(
    factory,        # 异步数据库 Session 工厂，用于创建数据库会话及事务。
    *,                      # 后续参数必须通过关键字形式传递。
    knowledge_base_id,      # 文档所属的知识库 ID。
    category_id,            # 文档所属的分类 ID。
    logical_id,             # 逻辑文档 ID，用于关联同一份文档的新旧版本。
    filename,               # 原始文件名称。
    content,                # 待处理的文档字节数据。
    store,       # 向量存储组件，提供向量索引配置及相关操作。
    extracted_text=False,   # 是否已经完成文档正文提取，默认尚未提取。
    parent_child=False      # 是否启用父子文档切分策略，默认使用普通切分。
):
    """
    文档版本准备函数。

    职责：
    1. 对文档进行解析和切分。
    2. 校验知识库及文档分类，并锁定相关记录。
    3. 检查是否存在可以复用的文档版本及索引任务。
    4. 创建候选文档版本，记录版本发布依据。
    5. 保存文档片段及索引输入快照，登记待执行的索引任务。
    """
    # 1. 解析和切分文档(RAG核心)。
    # 将同步的文档处理操作放入线程池，避免阻塞异步事件循环。（run_in_threadpool() 将同步函数放到线程池中执行，并异步等待执行结果。）
    # 在开启数据库事务之前完成耗时操作，避免长时间持有数据库锁。
    text, sections, parts = await run_in_threadpool(
        _prepare_text,   # 实际负责文档准备的函数。
        filename,   # 原始文件名称，用于辅助判断文档格式。
        content,         # 待处理的文档字节数据。
        extracted_text,  # 是否已经完成文档正文提取。
        parent_child     # 是否启用父子文档切分策略。
    )

    now = timestamp()             # 获取当前时间，用于记录创建及更新时间。
    digest = _digest(text)        # 计算文档正文的哈希摘要，用于内容识别及查重。正文摘要用于判断内容是否一样。
    target = _index_target(store) # 获取当前向量索引的目标配置。索引配置摘要用于判断向量索引的构建环境是否一样。

    # 2. 开启数据库事务，保证版本、片段和索引任务统一提交。
    # 这行代码负责创建数据库会话并开启事务。正常执行结束时自动提交，发生异常时自动回滚。
    async with factory.begin() as session:
        # 锁定知识库记录，避免相关操作并发修改知识库状态。
        # 异步执行查询，获取第一条结果中的标量值；这里预期获得 KnowledgeBase ORM 对象，如果不存在则返回 None。
        catalog = await session.scalar(
            select(KnowledgeBase)
            .where(KnowledgeBase.id == knowledge_base_id)
            .with_for_update()  # 对查询到的数据库记录加行级锁。(当前事务暂时锁定查询到的数据库记录，防止其他事务同时对这些记录执行冲突操作。)
        )

        # 获取文档分类并加共享锁，避免文档版本提交前分类被并发删除或修改。(共享锁的主要目的是防止分类被其他事务修改或删除，同时允许其他事务也对这个分类进行兼容的锁定操作。)
        # 共享锁的核心是：允许其他事务共同保护数据，但不允许其他事务在保护期间修改或删除数据。
        # session.get() 用于根据主键获取数据库记录。
        category = await session.get(
            DocumentCategory,
            category_id,
            with_for_update={'read': True}  # 在 PostgreSQL 中通常对应 FOR SHARE 共享行锁。
        )

        # 校验知识库和文档分类是否存在，以及分类是否已启用。
        if catalog is None or category is None or not category.enabled:
            # 由于异常发生在事务内部，因此正常的事务上下文管理机制会执行回滚。
            raise VersionConflict('知识库或文档分类不存在')

        # 已有逻辑文档时锁定该文档；新增文档时创建逻辑文档。
        # 通过锁定逻辑文档，串行分配同一文档的版本号。(串行就是按顺序执行，而不是同时执行。)
        logical = await _lock_or_create_logical_document(
            session,
            knowledge_base_id,  # 文档所属的知识库 ID。
            logical_id,         # 目标逻辑文档 ID。
            filename,           # 原始文件名称。
            now                 # 当前时间。
        )

        # 3. 替换已有逻辑文档时，检查是否存在可复用的索引任务。(判断是否属于替换已有文档的场景。只有已有逻辑文档 ID 时，才进入后续的复用检查。)
        # 相同正文采用不同切分策略时，仍允许分别创建版本。
        if logical_id:
            prior = await _find_reusable_task(
                session,
                logical,       # 当前逻辑文档对象。
                category_id,   # 文档分类 ID。
                digest,        # 文档正文摘要。
                target,        # 向量索引目标配置。
                parent_child   # 是否使用父子文档切分。
            )

            # 存在符合复用条件的任务时，直接返回已有登记信息，不再重复创建文档版本和索引任务。
            # 这里体现了幂等性设计的思想：符合复用条件的重复上传，不需要重复创建数据或重复构建索引。
            if prior:
                return {
                    'operation_id': prior.operation_id,        # 已有索引任务的操作 ID。
                    'document_id': prior.document_id,          # 已有文档版本 ID。
                    'logical_id': logical.logical_document_id, # 逻辑文档 ID。
                    'status': prior.status,                    # 已有索引任务的状态。
                    'reused': True                             # 标记本次复用了已有任务。
                }

        # 4. 创建新的候选文档版本。
        # 递增逻辑文档的版本计数器，为新版本分配版本号。
        logical.version_counter += 1

        # 这里创建一个 SQLAlchemy ORM 对象，准备将新版本登记到 PostgreSQL 中。
        document = Document(
            session_id=logical.storage_session_id,       # 逻辑文档所属的存储会话 ID。
            knowledge_base_id=knowledge_base_id,          # 文档所属的知识库 ID。
            file_name=filename,                          # 原始文件名称。
            knowledge_base_type=category_id,              # 文档分类 ID，按当前模型字段保存。
            content_hash=digest,                         # 文档正文摘要。
            content_sha256=digest,                       # 文档正文 SHA-256 摘要字段。
            logical_document_id=logical.logical_document_id,  # 所属逻辑文档 ID。
            version_number=logical.version_counter,      # 新版本的版本号。
            auto_publish_version=logical.state_version,  # 记录创建时的逻辑文档状态版本。(它不是文档版本号，而是用于后续发布状态校验的版本依据。)
            created_at=now                               # 文档版本创建时间。
        )

        # 将新文档版本对象加入当前数据库会话。
        # 将 ORM 对象登记到当前 Session 中，等待写入数据库。这一步不等于数据库事务已经提交。
        session.add(document)

        # 将待写入的数据同步至数据库，取得数据库生成的文档 ID。(数据库执行插入操作后，将生成的 ID 返回给 SQLAlchemy。)
        # 此时事务尚未提交，后续失败仍然可以回滚。
        await session.flush()

        # 5.保存文档 Chunk（RAG 重点）
        # 将文档切分得到的数据保存为 Chunk 记录，并关联到刚刚创建的文档版本。
        chunks = await _save_version_chunks(
            session,
            document,  # 新创建的文档版本对象。
            sections,  # 文档解析、切分得到的章节数据。
            parts,     # 文档解析、切分得到的片段数据。
            now        # 当前时间。
        )

        # 生成索引输入清单(本次索引任务的验收依据)，记录本次索引依赖的 Chunk 信息，用于后续验证实际索引输入与登记时的输入是否一致。
        manifest = _chunk_manifest(chunks)

        # 创建待执行的索引任务，同时保存索引配置及输入快照，方便后续校验索引输入是否发生变化。
        # 这里不是立即调用 Embedding 或 Milvus，而是先在 PostgreSQL 中登记一个索引任务。
        task = IndexTask(
            operation_id=uuid4().hex,       # 生成索引操作的唯一标识。(生成一个随机 UUID，并转换为不带连字符的十六进制字符串。)
            document_id=document.id,        # 当前具体文档版本 ID。
            status='pending',               # 初始索引状态为待处理。
            target_profile_json=target,     # 保存索引目标配置快照。(本次索引任务应该按照什么配置执行？)
            target_sha256=_digest(target),  # 计算索引目标配置的摘要。
            input_manifest_json=manifest,   # 保存索引输入清单快照。(本次索引任务应该处理哪些 Chunk？这些 Chunk 应该是什么内容？)
            input_sha256=_digest(manifest), # 计算索引输入清单的摘要。
            expected_chunk_count=len(chunks), # 记录预期处理的 Chunk 数量。
            created_at=now,                 # 索引任务创建时间。
            updated_at=now                  # 索引任务更新时间。
        )

        # 将索引任务加入当前数据库会话。
        session.add(task)

        # 返回新版本及索引任务的登记结果。
        # 正常退出 begin() 上下文时，版本、片段和任务一起提交。
        return {
            'operation_id': task.operation_id,         # 新索引任务的操作 ID。
            'document_id': document.id,                # 新创建的文档版本 ID。
            'logical_id': logical.logical_document_id, # 所属逻辑文档 ID。
            'status': 'pending',                       # 索引任务处于待处理状态。
            'reused': False                            # 本次创建了新版本，未复用任务。
        }
        # 注意，虽然 return 写在 async with 内部，但 Python 仍然会先执行上下文管理器的退出逻辑。
        # 因此，在正常退出 factory.begin() 时，会先完成事务提交，再将结果返回给调用者。如果提交失败，则会抛出异常，而不是正常返回。


async def _lock_or_create_logical_document(
    session,  # 当前数据库会话。
    knowledge_base_id,      # 文档所属的知识库 ID。
    logical_id,             # 目标逻辑文档 ID，首次上传时可以为空。
    filename,               # 原始文件名称。
    now                     # 当前时间。
):
    """
    获取并锁定已有逻辑文档，或创建新的逻辑文档。

    职责：
    1. 根据知识库 ID 确定文档的存储范围。
    2. 替换文档时，校验并锁定已有逻辑文档。
    3. 首次上传时，准备知识库存储会话并创建逻辑文档。
    """
    # 1. 根据知识库 ID 构造统一的文档存储范围标识。同一个知识库下的文档可以使用同一个知识库存储会话。
    scope = f'knowledge_base:{knowledge_base_id}'

    # 2. 存在逻辑文档 ID 时，说明需要为已有文档新增版本。
    # 如果存在逻辑文档 ID，进入已有文档处理逻辑。否则进入首次上传逻辑。
    if logical_id:
        # 同时校验逻辑文档 ID、知识库 ID 和存储范围，
        # 避免调用方跨知识库或跨存储范围修改文档。
        # 对查询到的逻辑文档加行锁，保证版本号串行分配。
        logical = await session.scalar(
            select(LogicalDocument)
            .where(
                LogicalDocument.logical_document_id == logical_id,  # 找到指定逻辑文档
                LogicalDocument.knowledge_base_id == knowledge_base_id,        # 确认文档属于指定知识库
                LogicalDocument.storage_session_id == scope,                   # 确认文档属于正确的存储范围
            )
            .with_for_update()    # 对查找到的逻辑文档记录加锁，保护后续版本计数器更新。
        )

        # 校验逻辑文档是否存在，以及是否处于启用状态。
        if logical is None or not logical.enabled:
            raise VersionConflict('逻辑文档不存在或已停用')

        # 返回已经查询并锁定的逻辑文档对象。
        # 如果校验通过，直接返回已有逻辑文档，不再执行后面的创建逻辑。
        return logical

    # 3. 首次上传时，检查当前知识库是否已经存在对应的存储会话。
    # 根据主键查询 Conversation 记录。假设：scope = "knowledge_base:101"，那么就是查询 ID 为 knowledge_base:101 的会话记录是否存在。
    if await session.get(Conversation, scope) is None:
        # 如果不存在，则创建一个用于知识库存储的会话。
        session.add(
            Conversation(
                id=scope,               # 知识库存储会话的唯一标识。
                mode='knowledge_base',  # 标记该会话用于知识库存储。
                created_at=now,         # 存储会话创建时间。
                updated_at=now          # 存储会话更新时间。
            )
        )

        # 将新增会话同步到数据库，但暂不提交当前事务。
        await session.flush()

    # 4. 创建新的逻辑文档，作为后续所有文档版本的统一身份。
    # 这一步只创建逻辑文档的身份，还没有创建具体的文档版本。可以理解为先创建一个用于管理所有版本的容器。
    logical = LogicalDocument(
        logical_document_id=uuid4().hex,  # 生成逻辑文档的唯一标识。
        storage_session_id=scope,         # 关联当前知识库的存储会话。
        knowledge_base_id=knowledge_base_id,  # 文档所属的知识库 ID。
        display_name=filename,            # 逻辑文档的显示名称。
        version_counter=0,                # 初始化文档版本计数器，尚未分配版本。
        state_version=1,                  # 初始化逻辑文档的状态版本。
        created_at=now,                   # 逻辑文档创建时间。
        updated_at=now                    # 逻辑文档更新时间。
    )

    # 将新的逻辑文档加入当前数据库会话。
    session.add(logical)
    # 将逻辑文档同步至数据库，使后续版本记录可以与其建立关联。
    await session.flush()
    # 返回新创建的逻辑文档对象。
    return logical
    # 注意，当前函数并没有自己开启和提交事务。它使用的是 stage_version() 传入的 session，因此这些数据库操作仍然属于外层事务。


async def _find_reusable_task(
    session,       # 当前数据库会话。
    logical,       # 已有逻辑文档对象。
    category_id,   # 当前选择的文档分类 ID。
    digest,        # 本次上传正文的 SHA-256 摘要。
    target,        # 当前向量索引目标配置。
    parent_child   # 本次是否使用父子文档切分策略。
):
    """
    查找符合复用条件的文档索引任务。

    职责：
    1. 判断文档版本是否使用父子切分策略。
    2. 检查是否存在最新的待处理或失败替换任务。
    3. 根据版本状态、正文摘要、分类、索引配置及切分策略查找任务。
    4. 只复用当前生效版本或符合条件的最新待替换版本。
    """
    # 1. 构造 EXISTS 子查询，判断候选文档版本是否存在关联的父块。
    # 用于区分普通切分版本和父子切分版本。
    has_parents = (
        select(ParentChunk.document_id)
        .where(ParentChunk.document_id == Document.id)
        .exists()  # EXISTS 是 SQL 中用于判断某个查询是否存在结果的表达式。
    )

    # 2. 为文档表和索引任务表创建别名，方便在子查询中独立查询最新替换版本。
    # aliased() 用于创建 ORM 模型的查询别名。类似 SQL 中的：SELECT * FROM documents AS candidate
    candidate = aliased(Document)       # 文档表的查询别名。
    candidate_task = aliased(IndexTask) # 索引任务表的查询别名。

    # 3. 判断当前逻辑文档是否存在最新的待替换任务。
    # 最新版本必须处于 active 生命周期状态，且对应索引任务处于 pending 或 failed 状态。
    has_replacement = (
        select(candidate.id)  # 查询候选文档版本 ID
        .join(                # 关联对应索引任务
            candidate_task,
            candidate_task.document_id == candidate.id
        )
        .where(
            candidate.logical_document_id == logical.logical_document_id,  # 属于同一逻辑文档
            candidate.version_number == logical.version_counter,  # 是最新分配的版本
            candidate.lifecycle_state == 'active',  # 版本生命周期状态有效
            candidate_task.status.in_(('pending', 'failed'))  # 索引任务待执行或已经失败
        )
        .exists()  # 判断是否存在这样的记录
    )

    # 4. 查询符合复用条件的索引任务。
    # 执行 SQL 查询并返回匹配的 IndexTask 对象；如果不存在，则返回 None。
    return await session.scalar(
        # 关联文档版本和索引任务。目的是通过文档版本与索引任务之间的关联，同时检查两个表中的字段。
        select(IndexTask)
        .join(Document, Document.id == IndexTask.document_id)  # 关联索引任务表与文档版本表。
        .where(
            Document.logical_document_id == logical.logical_document_id,  # 只查询属于当前逻辑文档的版本。
            Document.lifecycle_state == 'active',  # 只查询生命周期状态为 active 的文档版本。
            # 候选版本必须满足以下两种情况之一：
            # ① 最新版本的索引任务处于 pending 或 failed 状态。
            # ② 当前生效版本，且不存在最新的待替换任务。
            or_(
                and_(
                    Document.version_number == logical.version_counter,
                    IndexTask.status.in_(('pending', 'failed'))
                ),
                and_(
                    Document.id == logical.current_document_id,
                    ~has_replacement  # 表示对 SQL 表达式取反，即 NOT EXISTS
                ),
            ),
            Document.content_sha256 == digest,   # 校验候选版本正文是否与本次上传正文一致。
            Document.knowledge_base_type == category_id,   # 校验候选版本所属分类是否与本次上传分类一致。
            IndexTask.target_sha256 == _digest(target),  # 校验候选任务的索引目标配置是否与当前配置一致。
            has_parents == parent_child  # 校验候选版本的父块存在情况是否与当前切分策略一致。
        )
        .order_by(Document.version_number.desc())  # 按版本号降序排列，优先选择版本号较大的候选版本。
        .limit(1)  # 最多返回一条符合条件的索引任务。
    )


async def _save_version_chunks(
    session,   # 当前数据库会话。
    document,  # 已经创建的具体文档版本对象。
    sections,  # 父块及其子块的结构化数据。
    parts,     # 统一格式的 (父块编号, Chunk 正文) 列表。
    now        # 当前时间。
) -> list[Chunk]:
    """
    保存具体文档版本对应的父块及子块。

    职责：
    1. 优先保存父块及其章节信息。
    2. 保存普通 Chunk 或父子切分产生的子块。
    3. 建立文档版本、父块和子块之间的关联关系。
    4. 获取稳定的子块 ID，供索引任务登记及失败重试使用。
    """
    # 1. 存在父块数据时，先保存父块记录。(普通文档切分时：sections = []，因此直接跳过父块保存逻辑。)
    # 后续子块可以通过文档版本 ID 和父块编号建立关联。
    if sections:
        # session.add_all() 用于将多个 ORM 对象加入数据库会话。
        session.add_all(
            ParentChunk(
                document_id=document.id,          # 父块所属的具体文档版本 ID。
                chunk_index=position,             # 父块在当前文档版本中的编号。
                section_path=section.section_path, # 父块对应的章节路径。
                chunk_text=section.text            # 父块的完整正文。
            )
            for position, section in enumerate(sections, 1)
        )

        # 将父块记录同步至数据库，但不提交当前事务。
        # 保证后续保存子块时，对应的父块记录已经存在。
        await session.flush()

    # 2. 遍历所有待索引片段，创建普通 Chunk 或子块记录。
    chunks = [
        Chunk(
            document_id=document.id,  # Chunk 所属的具体文档版本 ID。
            file_name=document.file_name,  # Chunk 对应的原始文件名称。
            chunk_index=position,     # Chunk 在当前文档版本中的编号。
            parent_chunk_index=parent, # 所属父块编号；普通切分时为 None。
            chunk_text=part,           # Chunk 正文。
            text_length=len(part),     # Chunk 正文的字符数量。(这里记录的是 Python 字符串的长度，不是文件字节数，也不是大模型的 Token 数量。len("你好") # 2、len("你好".encode()) # 6)
            created_at=now             # Chunk 创建时间。
        )
        for position, (parent, part) in enumerate(parts, 1)
    ]

    # 3. 将所有 Chunk 记录批量加入当前数据库会话。
    session.add_all(chunks)

    # 4. 将 Chunk 同步至数据库，取得数据库生成的稳定 Chunk ID。
    # 索引任务将使用这些 ID 记录输入快照，失败重试时也使用相同的 ID。
    await session.flush()

    # 5. 返回已获得数据库主键的 Chunk 对象列表。
    return chunks


async def execute_index(factory, *, knowledge_base_id, logical_id, document_id, store, embed,
                        expected_version=None):
    """失败后保留原 Chunk ID 重试，只有认领者可以写入最终状态。"""
    token = uuid4().hex
    # 1. 用短事务认领任务，核对输入并取出已有的子块 ID 和正文。
    storage_scope, chunks = await _claim_index(
        factory, knowledge_base_id, logical_id, document_id,
        token=token, target=_index_target(store), expected_version=expected_version,
    )

    # 2. 事务结束后再调用 Embedding 和 Milvus，避免数据库锁跨网络等待。
    error = None
    phase = 'embedding'
    try:
        vectors = await run_in_threadpool(embed, tuple(text for _, text in chunks))
        # ID 和向量必须一一对应。重试会用同一主键覆盖已有向量。
        rows = [ChunkVector(storage_scope, knowledge_base_id, document_id, chunk_id, vector, text=text)
                for (chunk_id, text), vector in zip(chunks, vectors, strict=True)]
        phase = 'milvus_upsert'
        await run_in_threadpool(store.upsert, rows, profile=store.profile)
    except Exception as exc:
        # 记录故障阶段，避免外部 SDK 异常携带正文、凭据或请求详情。
        logger.warning('文档索引失败 document_id=%s phase=%s error_type=%s',
                       document_id, phase, type(exc).__name__)
        error = 'vector_index_failed'

    # 3. 用另一个短事务确认结果。成功且发布状态仍匹配时，才切换当前版本。
    return await _finish_index(factory, knowledge_base_id, logical_id, document_id, token=token, error=error)


async def prepare_existing_index(factory, *, knowledge_base_id, document_id, store):
    """为已保存正文建立索引，沿用文档和片段 ID。"""
    async with factory.begin() as session:
        logical_id = await session.scalar(select(Document.logical_document_id).where(
            Document.id == document_id, Document.knowledge_base_id == knowledge_base_id))
        if logical_id is None:
            raise LookupError('当前知识库没有可建立索引的此文档')
        logical, document, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        if (not logical.enabled or document.lifecycle_state != 'active'
                or document.version_number != logical.version_counter):
            raise VersionConflict('只能为当前可维护的文档建立索引')
        if task and task.status != 'not_requested':
            return logical_id, task.operation_id, None
        chunks = list(await session.scalars(select(Chunk).where(Chunk.document_id == document_id)
                                           .order_by(Chunk.chunk_index)))
        if not chunks:
            raise VersionConflict('文档没有可建立索引的文本片段')
        now = timestamp()
        if task is None:
            task = IndexTask(operation_id=uuid4().hex, document_id=document_id, state_version=1, created_at=now)
            session.add(task)
        else:
            task.state_version += 1
        manifest = _chunk_manifest(chunks)
        target = _index_target(store)
        task.status = 'pending'
        task.input_manifest_json, task.input_sha256 = manifest, _digest(manifest)
        task.target_profile_json, task.target_sha256 = target, _digest(target)
        task.expected_chunk_count, task.updated_at = len(chunks), now
        document.auto_publish_version = logical.state_version
        return logical_id, task.operation_id, task.state_version


async def _claim_index(factory, knowledge_base_id, logical_id, document_id, *, token, target, expected_version):
    async with factory.begin() as session:
        logical, version, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        # 版本仍可执行、任务未被占用且配置一致，才允许本次认领。
        if (not logical.enabled or version.lifecycle_state != 'active' or not task
                or version.version_number != logical.version_counter
                or task.status not in ('pending', 'failed') or task.attempt_token
                or (expected_version is not None and task.state_version != expected_version)
                or task.target_profile_json != target or task.target_sha256 != _digest(target)):
            raise VersionConflict('索引无法认领或目标配置已变化')
        chunks = list(await session.scalars(select(Chunk).where(Chunk.document_id == document_id)
                                           .order_by(Chunk.chunk_index)))
        # 用登记时的快照检查片段数量、内容与父块关系。
        manifest = _chunk_manifest(chunks)
        if (len(chunks) != task.expected_chunk_count or _digest(manifest) != task.input_sha256
                or manifest != task.input_manifest_json):
            raise VersionConflict('索引输入摘要已变化')

        task.status = 'pending'
        # 保存认领令牌，只有持有同一令牌的执行者才能确认任务结果。
        task.attempt_token = token
        task.owner_instance_id = token
        task.claimed_at = task.updated_at = timestamp()
        task.attempt_count += 1
        task.state_version += 1
        return version.session_id, [(chunk.id, chunk.chunk_text) for chunk in chunks]


async def _finish_index(factory, knowledge_base_id, logical_id, document_id, *, token, error):
    async with factory.begin() as session:
        logical, version, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        # 任务被接管后，旧执行者即使拿到了 Milvus 结果也不能更新状态。
        if not task or task.attempt_token != token:
            raise VersionConflict('索引认领已变化')
        task.attempt_token = task.owner_instance_id = task.claimed_at = None
        task.error_code = error
        task.updated_at = timestamp()
        task.state_version += 1
        # 写入失败时只记录任务结果，问答继续使用原生效内容。
        task.status = 'failed' if error else 'ready'
        # 写入成功仍需确认这次替换最新，且等待期间生效状态未被其他操作改变。
        published = (not error and bool(logical.enabled) and version.lifecycle_state == 'active'
                     and version.version_number == logical.version_counter
                     and version.auto_publish_version == logical.state_version)
        if published:
            # 与 ready 状态在同一事务提交，检索才能看见新内容。
            if version.file_name and logical.current_document_id != version.id:
                if logical.current_document_id is None:
                    previous_name = await session.scalar(select(Document.file_name).where(
                        Document.logical_document_id == logical_id, Document.version_number < version.version_number,
                    ).order_by(Document.version_number).limit(1))
                else:
                    previous_name = await session.scalar(select(Document.file_name).where(
                        Document.id == logical.current_document_id))
                # 展示名称仍等于原文件名时才跟随新文件，保留用户手动命名。
                if logical.display_name == previous_name:
                    logical.display_name = version.file_name
            logical.current_document_id = version.id
            logical.state_version += 1
            logical.updated_at = version.published_at = task.updated_at
        return {'status': task.status, 'published': published}


async def ingest_document(
    factory,          # 推测为数据库 Session 工厂，用于创建数据库会话
    *,                        # * 表示后面的参数必须通过关键字传递，不能按照位置传递。这样设计可以避免参数较多时传错位置，同时提高代码可读性。
    knowledge_base_id,        # 知识库 ID
    category_id,              # 文档分类 ID
    logical_id,               # 逻辑文档 ID，标识同一份文档，版本更新时保持不变。
    filename,                 # 原始文件名称
    document_text,   # 已经解析完成的文档正文
    store,                    # 存储组件
    embed,                    # Embedding 组件或向量化函数
    parent_child=False  # 是否启用父子文档切分模式，默认关闭
):
    """
    文档入库业务编排函数。

    职责：
    1. 保存文档正文、登记文档版本及索引任务。
    2. 执行待处理的索引任务。
    3. 通过索引执行流程完成向量写入及版本发布。
    4. 返回文档版本登记结果。
    """
    # 1. 登记待处理的文档版本及索引任务。可以理解为文档正式完成索引之前的准备阶段。
    # 此阶段不会直接替换已有生效版本，旧版本仍可正常检索。
    staged = await stage_version(
        factory,
        knowledge_base_id=knowledge_base_id,  # 文档所属的知识库 ID。
        category_id=category_id,  # 文档所属的分类 ID。
        logical_id=logical_id,  # 逻辑文档 ID，用于关联同一份文档的新旧版本。
        filename=filename,  # 原始文件名称。
        content=document_text.encode(),  # 将文档正文从字符串转换为 UTF-8 字节数据。这里采用字节数据传递正文，可能是为了统一底层文档存储接口。
        store=store,  # 传入存储组件。
        extracted_text=True,  # 标记传入的内容已经完成正文提取。
        parent_child=parent_child  # 指定是否启用父子文档切分模式。
    )

    # 2. 判断索引任务是否处于待处理状态。
    # 仅执行 pending 状态的任务，避免自动执行其他状态的任务。
    if staged['status'] == 'pending':
        # 执行索引任务，等待索引处理完成。
        # 已失败的复用任务需要由用户显式触发重试。
        await execute_index(
            factory,
            knowledge_base_id=knowledge_base_id,
            logical_id=staged['logical_id'],  # 使用版本登记后确定的逻辑文档 ID。
            document_id=staged['document_id'],  # 使用版本登记后确定的具体文档版本 ID。
            store=store,  # 传入存储组件。
            embed=embed  # 传入 Embedding 组件。
        )

    # 3. 返回文档版本及索引任务的登记结果。
    return staged
