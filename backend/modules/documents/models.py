"""文档版本和索引、删除任务的 PostgreSQL 模型。"""
from sqlalchemy import JSON, BigInteger, CheckConstraint, ForeignKey, ForeignKeyConstraint, Identity, Index, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.postgres import Base


class LogicalDocument(Base):
    __tablename__ = 'logical_documents'
    __table_args__ = (
        CheckConstraint('version_counter >= 0 and state_version > 0 and enabled IN (0, 1)', name='ck_pg_logical_state'),
        Index('ix_pg_logical_scope', 'knowledge_base_id', 'storage_session_id'),
    )

    logical_document_id: Mapped[str] = mapped_column(Text, primary_key=True)
    storage_session_id: Mapped[str] = mapped_column(Text)
    knowledge_base_id: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    current_document_id: Mapped[int | None] = mapped_column(ForeignKey('documents.id', name='fk_pg_current_document', use_alter=True, ondelete='SET NULL', deferrable=True, initially='DEFERRED'))
    version_counter: Mapped[int] = mapped_column(server_default='0')
    state_version: Mapped[int] = mapped_column(server_default='1')
    enabled: Mapped[int] = mapped_column(server_default='1')
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)


class Document(Base):
    __tablename__ = 'documents'
    __table_args__ = (
        CheckConstraint("lifecycle_state IN ('active', 'deleting') AND lifecycle_version > 0", name='ck_pg_document_state'),
        UniqueConstraint('logical_document_id', 'version_number', name='uq_pg_document_version'),
        Index('ix_pg_document_kb', 'knowledge_base_id'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey('chat_sessions.id', ondelete='CASCADE'))
    file_name: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(Text, server_default='upload')
    created_at: Mapped[str] = mapped_column(Text)
    knowledge_base_type: Mapped[str] = mapped_column(Text, server_default='general')
    department: Mapped[str | None] = mapped_column(Text)
    process_type: Mapped[str | None] = mapped_column(Text)
    process_status: Mapped[str] = mapped_column(Text, server_default='active')
    knowledge_base_id: Mapped[str] = mapped_column(Text)
    lifecycle_state: Mapped[str] = mapped_column(Text, server_default='active')
    lifecycle_version: Mapped[int] = mapped_column(server_default='1')
    logical_document_id: Mapped[str | None] = mapped_column(ForeignKey('logical_documents.logical_document_id'))
    version_number: Mapped[int | None]
    content_sha256: Mapped[str | None] = mapped_column(Text)
    metadata_sha256: Mapped[str | None] = mapped_column(Text)
    auto_publish_version: Mapped[int | None]
    published_at: Mapped[str | None] = mapped_column(Text)


class ParentChunk(Base):
    __tablename__ = 'document_parent_chunks'

    document_id: Mapped[int] = mapped_column(ForeignKey('documents.id', ondelete='CASCADE'), primary_key=True)
    chunk_index: Mapped[int] = mapped_column(primary_key=True)
    section_path: Mapped[list[str]] = mapped_column(JSON)
    chunk_text: Mapped[str] = mapped_column(Text)


class Chunk(Base):
    __tablename__ = 'document_chunks'
    __table_args__ = (
        UniqueConstraint('document_id', 'chunk_index', name='uq_pg_chunk_position'),
        ForeignKeyConstraint(['document_id', 'parent_chunk_index'],
                             ['document_parent_chunks.document_id', 'document_parent_chunks.chunk_index'],
                             name='fk_pg_chunk_parent_in_version'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey('documents.id', ondelete='CASCADE'))
    file_name: Mapped[str | None] = mapped_column(Text)
    chunk_index: Mapped[int]
    parent_chunk_index: Mapped[int | None]
    chunk_text: Mapped[str] = mapped_column(Text)
    text_length: Mapped[int]
    created_at: Mapped[str] = mapped_column(Text)


class IndexTask(Base):
    __tablename__ = 'rag_index_tasks'
    __table_args__ = (
        CheckConstraint("status IN ('not_requested', 'pending', 'ready', 'failed') AND expected_chunk_count > 0 AND attempt_count >= 0 AND state_version > 0", name='ck_pg_index_status'),
        CheckConstraint("(attempt_token IS NULL AND owner_instance_id IS NULL AND claimed_at IS NULL) OR (attempt_token IS NOT NULL AND owner_instance_id IS NOT NULL AND claimed_at IS NOT NULL AND status = 'pending')", name='ck_pg_index_owner'),
        CheckConstraint("(status = 'not_requested' AND target_profile_json IS NULL AND target_sha256 IS NULL) OR (status <> 'not_requested' AND target_profile_json IS NOT NULL AND target_sha256 IS NOT NULL)", name='ck_pg_index_profile'),
        Index('ix_pg_index_status', 'status', 'updated_at'),
    )

    operation_id: Mapped[str] = mapped_column(Text, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey('documents.id', ondelete='CASCADE'), unique=True)
    status: Mapped[str] = mapped_column(Text)
    input_manifest_json: Mapped[str] = mapped_column(Text)
    input_sha256: Mapped[str] = mapped_column(Text)
    target_profile_json: Mapped[str | None] = mapped_column(Text)
    target_sha256: Mapped[str | None] = mapped_column(Text)
    expected_chunk_count: Mapped[int]
    attempt_count: Mapped[int] = mapped_column(server_default='0')
    state_version: Mapped[int] = mapped_column(server_default='1')
    attempt_token: Mapped[str | None] = mapped_column(Text)
    owner_instance_id: Mapped[str | None] = mapped_column(Text)
    claimed_at: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)


class DeletionTask(Base):
    __tablename__ = 'document_deletion_tasks'
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'failed', 'completed') AND state_version > 0 AND attempt_count >= 0 AND (attempt_token IS NULL OR status = 'pending')", name='ck_pg_deletion_state'),
        Index('ix_pg_deletion_status', 'status', 'updated_at'),
    )

    operation_id: Mapped[str] = mapped_column(Text, primary_key=True)
    document_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    knowledge_base_id: Mapped[str] = mapped_column(Text)
    storage_session_id: Mapped[str] = mapped_column(Text)
    file_name: Mapped[str | None] = mapped_column(Text)
    vector_ids_json: Mapped[str] = mapped_column(Text)
    target_store_json: Mapped[str] = mapped_column(Text)
    target_sha256: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    state_version: Mapped[int] = mapped_column(server_default='1')
    attempt_token: Mapped[str | None] = mapped_column(Text)
    attempt_count: Mapped[int] = mapped_column(server_default='0')
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
    started_at: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[str | None] = mapped_column(Text)
    logical_document_id: Mapped[str | None] = mapped_column(Text)
    version_number: Mapped[int | None]
