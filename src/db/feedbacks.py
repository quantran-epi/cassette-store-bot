"""DB access for user feedbacks/góp ý (table `feedbacks`, additive only)."""

import aiosqlite

VALID_STATUSES = ("new", "approved", "rejected", "done")


async def create_feedback(
    db: aiosqlite.Connection,
    chat_id: int,
    user_id: int,
    sender_name: str,
    text: str,
) -> int:
    cursor = await db.execute(
        "INSERT INTO feedbacks (chat_id, user_id, sender_name, text) VALUES (?, ?, ?, ?)",
        (chat_id, user_id, sender_name, text),
    )
    await db.commit()
    return int(cursor.lastrowid)


async def get_feedback(db: aiosqlite.Connection, feedback_id: int) -> dict | None:
    async with db.execute("SELECT * FROM feedbacks WHERE id = ?", (feedback_id,)) as cur:
        row = await cur.fetchone()
        return dict(row) if row else None


async def list_feedbacks(
    db: aiosqlite.Connection, status: str | None = None, limit: int = 20
) -> list[dict]:
    if status and status in VALID_STATUSES:
        sql = "SELECT * FROM feedbacks WHERE status = ? ORDER BY id DESC LIMIT ?"
        params: tuple = (status, limit)
    else:
        sql = "SELECT * FROM feedbacks ORDER BY id DESC LIMIT ?"
        params = (limit,)
    async with db.execute(sql, params) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def update_feedback(
    db: aiosqlite.Connection,
    feedback_id: int,
    *,
    status: str | None = None,
    admin_note: str | None = None,
    decided_by: int | None = None,
    mark_done: bool = False,
) -> None:
    sets: list[str] = []
    params: list = []
    if status is not None:
        if status not in VALID_STATUSES:
            raise ValueError(f"invalid feedback status: {status}")
        sets.append("status = ?")
        params.append(status)
        if status in ("approved", "rejected"):
            sets.append("decided_at = CURRENT_TIMESTAMP")
    if decided_by is not None:
        sets.append("decided_by = ?")
        params.append(decided_by)
    if admin_note is not None:
        sets.append("admin_note = ?")
        params.append(admin_note)
    if mark_done:
        sets.append("done_at = CURRENT_TIMESTAMP")
    if not sets:
        return
    params.append(feedback_id)
    await db.execute(f"UPDATE feedbacks SET {', '.join(sets)} WHERE id = ?", params)
    await db.commit()
