from sqlalchemy import Column, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import relationship

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDMixin


class ChatSession(Base, UUIDMixin, TenantMixin, TimestampMixin):
    __tablename__ = "chat_sessions"

    user_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    patient_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("fhir_patients.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    title = Column(String(255), nullable=True)
    metadata_json = Column(JSONB, nullable=True, default=dict)
    # Persona pin (plan 87c §4.2): the conversation keeps resolving this
    # persona's published version. SET NULL so deleting a persona never
    # deletes chat history; the tombstone path is the normal delete.
    persona_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_personas.id", ondelete="SET NULL"),
        nullable=True,
    )
    persona_locale = Column(String(20), nullable=True)
    # Branch tree (family contract, plan 11 §6): the root of the visible
    # conversation. Service-enforced pointer — plain UUID, no FK, so the
    # session-delete cascade never fights dangling tree edges.
    active_root_id = Column(PG_UUID(as_uuid=True), nullable=True, index=True)

    messages = relationship(
        "ChatMessage",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ChatMessage.created_at",
        lazy="selectin",
    )


class ChatMessage(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "chat_messages"

    session_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role = Column(String(50), nullable=False)  # 'user', 'assistant', 'system'
    content = Column(JSONB, nullable=False)  # Supports text and future image blocks
    tool_calls = Column(JSONB, nullable=True)
    citations = Column(JSONB, nullable=True)
    # Per-turn persona attribution + frozen snapshot (plan 87c §4.2/§4.5.3):
    # ids, locale, prompt hash, skill version ids, bound tool keys,
    # tool-policy hash and the frozen variable snapshot. Never prompt text.
    metadata_json = Column(JSONB, nullable=True)
    # HITL cards are NOT stored here: they are rows in ``proposals``
    # (source='chat', source_ref = this message id, ordered by ordinal — plan 5).
    # The ADR-0015 wire ``tasks`` array is an in-memory projection attached by
    # ChatSessionService.attach_cards().
    # Branch tree (family contract, plan 11 §6): messages form a forest per
    # session — ``parent_id`` is the tree edge, ``active_child_id`` the
    # per-node variant pointer. Both service-enforced (no FKs): deletes
    # cascade from the session row and never trip tree edges.
    parent_id = Column(PG_UUID(as_uuid=True), nullable=True, index=True)
    active_child_id = Column(PG_UUID(as_uuid=True), nullable=True, index=True)

    session = relationship("ChatSession", back_populates="messages")

    # Composite for the chat-session load path: messages are always fetched
    # ``WHERE session_id = ? ORDER BY created_at`` (the relationship's
    # ``order_by``). The bare ``session_id`` index above serves point lookups;
    # this composite serves the ordered fan-out (audit B13).
    __table_args__ = (Index("ix_chat_messages_session_created_at", "session_id", "created_at"),)
