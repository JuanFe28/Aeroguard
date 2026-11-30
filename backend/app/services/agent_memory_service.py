"""
AeroGuard — Servicio de Memoria del Agente (Corto y Largo Plazo)

- Corto plazo: historial conversacional por sesión con compactación automática
  en `AgentSession.context_summary` cuando supera `COMPACTION_THRESHOLD` mensajes.
- Largo plazo: almacenamiento operativo persistente (`AgentMemory`) para recordar
  hechos del sitio, excepciones autorizadas y preferencias entre sesiones.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import AgentMemory, AgentMessage, AgentSession
from app.services.audit_service import log_audit

COMPACTION_THRESHOLD = 10
RECENT_WINDOW = 6
KEEP_UNCOMPACTED = 4
ALLOWED_MEMORY_CATEGORIES = {"site_fact", "authorized_exception", "operator_preference"}

_STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "de", "del", "en", "y", "o", "por",
    "para", "con", "sin", "que", "como", "sobre", "ante", "se", "al", "es", "son",
}


def _norm_tokens(text: str) -> set[str]:
    decomposed = unicodedata.normalize("NFKD", text or "")
    ascii_txt = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    return {t for t in re.findall(r"[a-z0-9_]{2,}", ascii_txt) if t not in _STOPWORDS}


def serialize_memory(mem: AgentMemory) -> dict[str, Any]:
    return {
        "id": mem.id,
        "scope": mem.scope,
        "key": mem.key,
        "content": mem.content,
        "category": mem.category,
        "created_by": mem.created_by,
        "is_active": bool(mem.is_active),
        "created_at": mem.created_at.isoformat() if mem.created_at else None,
        "updated_at": mem.updated_at.isoformat() if mem.updated_at else None,
    }


async def load_session_context(
    db: Optional[AsyncSession],
    *,
    session_id: Optional[str],
    user_id: str,
    user_role: str,
    recent_limit: int = RECENT_WINDOW,
) -> dict[str, Any]:
    """Carga mensajes recientes, resumen compacto y conteo total de una sesión."""
    if db is None or not session_id:
        return {"history": [], "context_summary": None, "total_messages": 0}

    sess = await db.get(AgentSession, session_id)
    if sess is None:
        return {"history": [], "context_summary": None, "total_messages": 0}

    if sess.user_id != user_id and user_role != "admin":
        return {"history": [], "context_summary": None, "total_messages": 0}

    all_msgs = (
        await db.execute(
            select(AgentMessage)
            .where(AgentMessage.session_id == session_id)
            .order_by(AgentMessage.created_at)
        )
    ).scalars().all()

    recent_slice = all_msgs[-recent_limit:] if recent_limit > 0 else []
    history = [{"sender": m.sender, "content": m.content[:400]} for m in recent_slice]
    return {
        "history": history,
        "context_summary": sess.context_summary,
        "total_messages": len(all_msgs),
    }


async def compact_session_if_needed(
    db: Optional[AsyncSession],
    *,
    session_id: Optional[str],
    threshold: int = COMPACTION_THRESHOLD,
) -> Optional[str]:
    """Resume mensajes antiguos en `context_summary` cuando se supera `threshold`."""
    if db is None or not session_id:
        return None

    sess = await db.get(AgentSession, session_id)
    if sess is None:
        return None

    all_msgs = (
        await db.execute(
            select(AgentMessage)
            .where(AgentMessage.session_id == session_id)
            .order_by(AgentMessage.created_at)
        )
    ).scalars().all()

    if len(all_msgs) <= threshold:
        return sess.context_summary

    older = all_msgs[:-KEEP_UNCOMPACTED]
    snippets: list[str] = []
    for m in older[-10:]:
        role_tag = "OP" if m.sender == "operator" else ("GRD" if m.sender == "guardrail" else "AG")
        clean_line = " ".join((m.content or "").split())
        if clean_line:
            snippets.append(f"[{role_tag}] {clean_line[:110]}")

    prev_summary = (sess.context_summary or "").strip()
    if prev_summary:
        new_set = set(snippets)
        prior_segments = [seg.strip() for seg in prev_summary.split(" | ") if seg.strip() and seg.strip() not in new_set]
        combined = prior_segments + snippets
        joined = " | ".join(combined)
        if len(joined) > 1200 and prior_segments:
            # Preserva hechos tempranos clave + los turnos más recientes sin exceder el presupuesto.
            early = prior_segments[:3]
            combined = early + snippets[-8:]
            joined = " | ".join(combined)
        summary_text = joined[-1200:]
    else:
        summary_text = " | ".join(snippets)[-1200:]

    sess.context_summary = summary_text
    await db.flush()
    return summary_text


async def save_site_memory(
    db: Optional[AsyncSession],
    *,
    key: str,
    content: str,
    category: str = "site_fact",
    username: str,
    user_id: Optional[str] = None,
    scope: str = "site",
) -> dict[str, Any]:
    """Guarda o actualiza un hecho operativo de largo plazo en `AgentMemory`."""
    if db is None:
        return {"saved": False, "reason": "Sin sesión de base de datos."}

    clean_key = (key or "").strip()[:120] or "hecho_operativo"
    clean_content = (content or "").strip()[:1500]
    if len(clean_content) < 4:
        return {"saved": False, "reason": "El contenido de memoria debe tener al menos 4 caracteres."}

    cat = category if category in ALLOWED_MEMORY_CATEGORIES else "site_fact"
    clean_scope = (scope or "site").strip()[:64] or "site"

    existing = (
        await db.execute(
            select(AgentMemory)
            .where(AgentMemory.scope == clean_scope)
            .where(AgentMemory.key == clean_key)
            .where(AgentMemory.is_active.is_(True))
        )
    ).scalars().first()

    if existing is not None:
        existing.content = clean_content
        existing.category = cat
        existing.created_by = username
        mem = existing
    else:
        mem = AgentMemory(
            scope=clean_scope,
            key=clean_key,
            content=clean_content,
            category=cat,
            created_by=username,
            is_active=True,
        )
        db.add(mem)

    await db.flush()
    try:
        db_user_id = user_id if (user_id and not str(user_id).startswith("user-")) else None
        await log_audit(
            db=db,
            action="AGENT_MEMORY_SAVED",
            resource="agent_memory",
            resource_id=mem.id,
            username=username,
            user_id=db_user_id,
            details={"key": mem.key, "category": mem.category, "scope": mem.scope},
        )
    except Exception:
        await db.commit()

    return {"saved": True, "memory": serialize_memory(mem)}


async def recall_site_memories(
    db: Optional[AsyncSession],
    *,
    query: str = "",
    limit: int = 5,
    scope: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Recupera memorias activas de largo plazo ordenadas por relevancia léxica + recencia."""
    if db is None:
        return []

    stmt = select(AgentMemory).where(AgentMemory.is_active.is_(True))
    if scope:
        stmt = stmt.where(AgentMemory.scope == scope)
    rows = (await db.execute(stmt.order_by(desc(AgentMemory.updated_at)).limit(60))).scalars().all()
    if not rows:
        return []

    q_tokens = _norm_tokens(query)
    scored: list[tuple[float, AgentMemory]] = []
    for idx, mem in enumerate(rows):
        m_tokens = _norm_tokens(f"{mem.key} {mem.content} {mem.category}")
        overlap = len(q_tokens & m_tokens) if q_tokens else 0
        recency_bonus = max(0.0, 0.5 - idx * 0.01)
        score = float(overlap * 2.0) + recency_bonus
        scored.append((score, mem))

    scored.sort(key=lambda item: item[0], reverse=True)
    if q_tokens:
        matched = [serialize_memory(m) | {"relevance": round(s, 2)} for s, m in scored if s >= 1.5]
        if matched:
            return matched[:limit]
    return [serialize_memory(m) | {"relevance": round(s, 2)} for s, m in scored[:limit]]


async def list_site_memories(
    db: Optional[AsyncSession],
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    if db is None:
        return []
    rows = (
        await db.execute(
            select(AgentMemory)
            .where(AgentMemory.is_active.is_(True))
            .order_by(desc(AgentMemory.updated_at))
            .limit(limit)
        )
    ).scalars().all()
    return [serialize_memory(m) for m in rows]


async def deactivate_site_memory(
    db: Optional[AsyncSession],
    *,
    memory_id: str,
    username: str,
    user_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    if db is None:
        return None
    mem = await db.get(AgentMemory, memory_id)
    if mem is None or not mem.is_active:
        return None
    mem.is_active = False
    await db.flush()
    try:
        db_user_id = user_id if (user_id and not str(user_id).startswith("user-")) else None
        await log_audit(
            db=db,
            action="AGENT_MEMORY_DELETED",
            resource="agent_memory",
            resource_id=mem.id,
            username=username,
            user_id=db_user_id,
            details={"key": mem.key},
        )
    except Exception:
        await db.commit()
    return serialize_memory(mem)
