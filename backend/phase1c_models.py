"""为明确授权的验收限定调用范围，复用项目现有模型客户端。"""
from threading import Lock

from backend.config import settings
from backend.llm.chat_model import stream_chat_model
from backend.llm.client import _validate_llm_settings
from backend.rag.embedding_client import generate_remote_embeddings
from backend.rag.milvus_adapter import EmbeddingProfile

_MAX_EMBEDDING_REQUESTS = 5
_MAX_ANSWER_REQUESTS = 5
RAG_ANSWER_MAX_TOKENS = 1024


def live_model_adapters(*, answer_budget=_MAX_ANSWER_REQUESTS, embedding_budget=_MAX_EMBEDDING_REQUESTS):
    import os

    if os.getenv('RAG_PHASE1C_ALLOW_PAID') != 'I_ACCEPT_MODEL_CHARGES':
        raise ValueError('真实模型需要显式费用授权')
    if not 1 <= answer_budget <= 25:
        raise ValueError('真实验收最多允许 25 次生成请求')
    if not 1 <= embedding_budget <= _MAX_EMBEDDING_REQUESTS:
        raise ValueError('真实验收最多允许 5 次查询向量请求')
    profile = EmbeddingProfile('openai', 'qwen3.7-text-embedding-flash', 1024, False)
    if (settings.embedding_provider, settings.embedding_model) != (profile.provider, profile.model):
        raise ValueError('模型配置与现有向量 Profile 不一致')
    if settings.llm_model in ('deepseek-chat', 'deepseek-reasoner'):
        raise ValueError('此验收入口需要仍受服务商支持的模型，请显式配置 LLM_MODEL')
    from langchain_deepseek import ChatDeepSeek

    api_key, base_url = _validate_llm_settings()
    chat = ChatDeepSeek(model=settings.llm_model, api_key=api_key, api_base=base_url,
                       max_retries=0, timeout=25, max_tokens=RAG_ANSWER_MAX_TOKENS)
    lock = Lock()
    calls = {'embed': 0, 'answer': 0}

    def reserve(key, maximum):
        with lock:
            if calls[key] >= maximum:
                raise ValueError('达到本进程的模型调用上限')
            calls[key] += 1

    def embed(texts):
        if len(texts) != 1 or len(texts[0].encode('utf-8')) > 1024:
            raise ValueError('真实验收只允许单个短文本查询，不运行文档批量索引')
        return generate_remote_embeddings(list(texts), before_batch=lambda: reserve('embed', embedding_budget),
                                          client_options=lambda: {'max_retries': 0, 'timeout': 20})

    def answer(prompt, evidence, question):
        budget = 4096 - len(prompt.encode('utf-8')) - len(question.encode('utf-8'))
        if budget < 1:
            raise ValueError('超过验收输入的字节预算')
        trimmed = evidence.encode('utf-8')[:budget].decode('utf-8', errors='ignore')
        reserve('answer', answer_budget)
        yield from stream_chat_model(chat, [
            {'role': 'system', 'content': prompt + '\n' + trimmed},
            {'role': 'user', 'content': question},
        ], require_complete=True)

    return profile, embed, answer
