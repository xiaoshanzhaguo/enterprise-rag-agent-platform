"""通过 OpenAI 兼容接口为检索和索引生成 Embedding。"""


from __future__ import annotations

# 导入缓存装饰器，避免每次生成 embedding 都重复加载本地模型
from functools import lru_cache
from typing import Any, Callable

# 导入 OpenAI 兼容客户端，用于云端 embedding 独立配置场景
from openai import OpenAI

# 导入统一配置对象，读取 embedding 提供方、模型名和云端配置
from backend.config import settings
# 导入专供云端 Embedding 使用的 OpenAI 兼容客户端创建函数。
# 聊天模型已经改为 LangChain ChatModel，因此这里不能再复用 get_client()。
from backend.llm.client import get_openai_compatible_client


# 云端 embedding 单批次最大文本数量。
# 阿里云等 OpenAI 兼容服务可能限制 input.contents 一次最多 10 条，因此这里统一按 10 条拆分。
REMOTE_EMBEDDING_BATCH_SIZE = 10


@lru_cache(maxsize=1)
def _create_embedding_client(base_url: str, api_key: str) -> OpenAI:
    """复用专用 Embedding 客户端和 HTTP 连接池。"""
    return OpenAI(api_key=api_key, base_url=base_url)


def get_remote_embedding_client(*, reuse_connection: bool = False) -> OpenAI:
    """
    获取云端 embedding 客户端。

    函数说明：
    1. 优先读取 EMBEDDING_BASE_URL 和 EMBEDDING_API_KEY。
    2. 如果没有单独配置 embedding 云端服务，则复用项目已有 OpenAI 兼容配置。
    3. 返回 OpenAI 兼容客户端，用于调用 embeddings.create。

    :return: OpenAI 兼容客户端
    """
    # 读取云端 embedding 独立服务地址；为空时表示复用大模型客户端
    base_url = settings.embedding_base_url
    # 读取云端 embedding 独立 Key；为空时表示复用大模型客户端
    api_key = settings.embedding_api_key

    # 如果没有单独配置云端 embedding 地址和 Key，则复用已有 OpenAI 兼容配置。
    if not base_url and not api_key:
        return get_openai_compatible_client()

    # 如果只配置了一半，就主动报错，避免请求时才出现更难定位的问题
    if not base_url or not api_key:
        raise ValueError("EMBEDDING_BASE_URL 和 EMBEDDING_API_KEY 需要同时配置。")

    # 批量生成复用连接；已有离线工具可继续自行管理专用客户端的关闭。
    if reuse_connection:
        return _create_embedding_client(base_url, api_key)
    return OpenAI(api_key=api_key, base_url=base_url)


def generate_embedding(text: str) -> list[float]:
    """
    为单段文本生成 embedding。

    函数说明：
    1. 接收一段文本。
    2. 调用 embedding 模型生成向量。
    3. 返回 float 列表，供向量库写入或查询使用。

    :param text: 需要生成 embedding 的文本
    :return: embedding 向量
    """
    # 调用批量函数，保持单条和多条生成逻辑一致
    embeddings = generate_embeddings([text])
    # 返回第一条 embedding；如果服务异常未返回，给出空列表
    return embeddings[0] if embeddings else []


def generate_embeddings(
    texts: list[str], *,
    before_batch: Callable[[], None] | None = None,
    client_options: Callable[[], dict[str, Any]] | None = None,
) -> list[list[float]]:
    """去除空文本并调用配置的 OpenAI 兼容 Embedding 服务。"""
    cleaned_texts = [text for text in texts if text and text.strip()]
    if not cleaned_texts:
        return []
    if settings.embedding_provider != "openai":
        raise ValueError("向量模式需要设置 EMBEDDING_PROVIDER=openai。")
    return generate_remote_embeddings(
        cleaned_texts, before_batch=before_batch, client_options=client_options,
    )


def generate_remote_embeddings(
    texts: list[str], *, before_batch: Callable[[], None] | None = None,
    client_options: Callable[[], dict[str, Any]] | None = None,
) -> list[list[float]]:
    """
    使用 OpenAI 兼容云端接口生成 embedding。

    函数说明：
    1. 获取云端 embedding 客户端。
    2. 使用 settings.embedding_model 指定云端模型。
    3. 将输入文本按 REMOTE_EMBEDDING_BATCH_SIZE 拆成多个小批次。
    4. 逐批调用 embedding 接口，兼容单次输入数量有限制的云厂商。
    5. 按原始文本顺序合并所有批次的 embedding 列表。

    :param texts: 已过滤后的有效文本列表
    :return: embedding 向量列表
    """
    # 创建或复用 OpenAI 兼容 embedding 客户端
    client = get_remote_embedding_client(reuse_connection=True)
    # 存放所有批次合并后的 embedding，顺序和输入文本保持一致
    embeddings: list[list[float]] = []

    # 按固定大小拆分文本，避免一次请求超过云端服务限制
    for start_index in range(0, len(texts), REMOTE_EMBEDDING_BATCH_SIZE):
        if before_batch is not None:
            before_batch()
        # 取出当前批次文本
        batch_texts = texts[start_index:start_index + REMOTE_EMBEDDING_BATCH_SIZE]
        # 调用 OpenAI 兼容 embedding 接口
        batch_client = client.with_options(**client_options()) if client_options is not None else client
        response = batch_client.embeddings.create(
            model=settings.embedding_model,
            input=batch_texts
        )
        # 响应可能乱序；index 是当前批次内的位置，不允许漏项、重复或越界。
        indexes = [item.index for item in response.data]
        if (len(indexes) != len(batch_texts) or any(type(index) is not int for index in indexes)
                or set(indexes) != set(range(len(batch_texts)))):
            raise ValueError("Embedding 响应位置与输入批次不匹配。")
        embeddings.extend(item.embedding for item in sorted(response.data, key=lambda item: item.index))

    # 返回合并后的 embedding 列表
    return embeddings
