"""Переписка мейкера и чекера по обычной проводке (по батчу — отдельная, в batches.py)."""
from __future__ import annotations
import datetime as dt

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import models as m
from . import services as svc


def _all(db: Session, pid: int) -> list[m.PostingComment]:
    return list(db.scalars(select(m.PostingComment).where(m.PostingComment.posting_id == pid).order_by(m.PostingComment.id)))


def _participant(db: Session, p: m.Posting, user: m.User) -> bool:
    return user.id in (p.maker_id, p.checker_id, p.approver_id) or any(c.author_id == user.id for c in _all(db, p.id))


def can_write(db: Session, p: m.Posting, user: m.User) -> bool:
    """Мейкер и чекер, открывший проводку (или писавший по ней раньше). Шаги цепочки и проводки батча своей переписки не имеют."""
    return not p.batch_id and not svc.is_step(p) and _participant(db, p, user)


def can_see(db: Session, p: m.Posting, user: m.User) -> bool:
    if p.batch_id or svc.is_step(p):
        return False
    if user.role == "controller" or _participant(db, p, user):
        return True
    return p.status == m.REVIEW and p.checker_id is None and user.id in [u.id for u in svc.eligible_checkers(db, p)]


def add(db: Session, user: m.User, p: m.Posting, text: str, kind: str = "comment") -> m.PostingComment:
    if not can_write(db, p, user):
        raise svc.DomainError("FORBIDDEN", "Писать в переписку по проводке могут её мейкер и чекер, открывший проводку для проверки", 403)
    text = (text or "").strip()
    if not text:
        raise svc.DomainError("COMMENT_REQUIRED", "Введите текст сообщения")
    if len(text) > 2000:
        raise svc.DomainError("VALIDATION_ERROR", "Сообщение не длиннее 2000 символов")
    c = m.PostingComment(posting_id=p.id, author_id=user.id, ts=dt.datetime.utcnow(), text=text, kind=kind)
    db.add(c)
    db.flush()
    mark_read(db, user, p, c.id)
    svc.audit(db, user.username, "posting.comment", f"posting:{p.id}", after={"kind": kind})
    return c


def mark_read(db: Session, user: m.User, p: m.Posting, last_id: int | None = None):
    if last_id is None:
        items = _all(db, p.id)
        if not items or not _participant(db, p, user):
            return
        last_id = items[-1].id
    r = db.scalar(select(m.PostingRead).where(m.PostingRead.posting_id == p.id, m.PostingRead.user_id == user.id))
    if r is None:
        db.add(m.PostingRead(posting_id=p.id, user_id=user.id, last_id=last_id))
    elif last_id > r.last_id:
        r.last_id = last_id


def dto(db: Session, p: m.Posting, user: m.User) -> list[dict]:
    if not can_see(db, p, user):
        return []
    out = []
    for c in _all(db, p.id):
        a = db.get(m.User, c.author_id)
        out.append({"id": c.id, "author": a.username, "author_name": a.full_name, "role": "мейкер" if c.author_id == p.maker_id else "чекер",
                    "ts": c.ts.isoformat(), "text": c.text, "kind": c.kind, "mine": c.author_id == user.id})
    return out


def remove(db: Session, pid: int):
    db.execute(delete(m.PostingComment).where(m.PostingComment.posting_id == pid))
    db.execute(delete(m.PostingRead).where(m.PostingRead.posting_id == pid))


def tasks(db: Session, user: m.User) -> list[dict]:
    """Непрочитанные сообщения для колокольчика."""
    read = {r.posting_id: r.last_id for r in db.scalars(select(m.PostingRead).where(m.PostingRead.user_id == user.id))}
    by_post: dict[int, list] = {}
    for c in db.scalars(select(m.PostingComment).order_by(m.PostingComment.id)):
        by_post.setdefault(c.posting_id, []).append(c)
    out = []
    for pid, items in by_post.items():
        new = [c for c in items if c.id > read.get(pid, 0) and c.author_id != user.id]
        p = db.get(m.Posting, pid)
        if not new or not p or not (user.id in (p.maker_id, p.checker_id, p.approver_id) or any(c.author_id == user.id for c in items)):
            continue
        if p.maker_id == user.id and p.status == m.REJECTED and any(c.kind == "reject" for c in new):
            continue                    # об отклонении уже есть задача «Проводка отклонена»
        last = new[-1]
        a = db.get(m.User, last.author_id)
        what = "отклонил проводку" if last.kind == "reject" else "написал"
        out.append({"kind": "posting_message", "title": f"Проводка №{p.id}: {a.username} {what}" + (f" (новых сообщений: {len(new)})" if len(new) > 1 else ""),
                    "detail": last.text[:200], "action": "Откройте проводку, прочитайте переписку и ответьте",
                    "route": {"page": "card", "id": p.id}, "ts": last.ts.isoformat()})
    return out
