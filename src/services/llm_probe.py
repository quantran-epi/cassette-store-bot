import logging

from openai import AsyncOpenAI

logger = logging.getLogger(__name__)

# Gateway errors that mean "this key/model pair will never work" — retrying the same
# model is pointless, so the bot must switch model instead of degrading output.
_MODEL_UNAVAILABLE_MARKERS = (
    "is not allowed to use model",
    "does not have access to model",
    "model_not_found",
    "unknown model",
    "insufficient_quota",
)


def is_model_unavailable_error(exc: Exception) -> bool:
    """True when the failure is a dead key/model pairing, not a transient hiccup."""
    status = getattr(exc, "status_code", None)
    if status in (401, 403, 404):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in _MODEL_UNAVAILABLE_MARKERS)


async def probe_model_reachability(
    client: AsyncOpenAI,
    candidate_model: str,
    timeout: float = 5.0,
) -> tuple[bool, str]:
    """Test candidate model with a 1-token probe. Returns (success, detail_message)."""
    try:
        await client.chat.completions.create(
            model=candidate_model,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=1,
            timeout=timeout,
        )
        return True, "Kết nối thành công (HTTP 200 OK)"
    except Exception as exc:
        return False, f"Lỗi phản hồi: {exc}"


async def pick_working_model(
    client: AsyncOpenAI,
    candidates: list[str],
    timeout: float = 5.0,
) -> str | None:
    """Return the first candidate model that answers a probe, else None."""
    for candidate in candidates:
        ok, detail = await probe_model_reachability(client, candidate, timeout=timeout)
        if ok:
            logger.warning("LLM_FAILOVER: switched to model %s", candidate)
            return candidate
        logger.error("LLM_MODEL_UNAVAILABLE: model=%s detail=%s", candidate, detail)
    return None


async def failover_active_model(bot_data: dict) -> str | None:
    """Swap to a reachable model, persist it, and update the live bot_data cache.

    Returns the new model id, or None when every candidate is unreachable.
    """
    from src.db.settings import get_json_setting, set_json_setting, set_setting

    settings = bot_data.get("settings")
    client = bot_data.get("openai_client")
    if not client:
        return None

    db = bot_data.get("db")
    app_context = bot_data.get("app_context")
    if db is None and app_context is not None:
        db = getattr(app_context, "db", None)

    current = bot_data.get("active_model_id") or getattr(
        settings, "nine_router_model_id", None
    )
    candidates: list[str] = []
    if db is not None:
        candidates = await get_json_setting(db, "available_models", default=[]) or []
    if not candidates:
        candidates = list(bot_data.get("available_models") or [])
    if not candidates:
        candidates = [m for m in (current, getattr(settings, "nine_router_model_id", None)) if m]

    candidates = [m for m in dict.fromkeys(candidates) if m != current]
    if not candidates:
        return None

    new_model = await pick_working_model(client, candidates)
    if not new_model:
        return None

    bot_data["active_model_id"] = new_model
    if db is not None:
        await set_setting(db, "active_model_id", new_model, description="Active LLM model")
        models = await get_json_setting(db, "available_models", default=[]) or []
        if current and current not in models:
            models.append(current)
        if new_model not in models:
            models.append(new_model)
        await set_json_setting(db, "available_models", models, description="Selectable models")
    logger.error("LLM_FAILOVER_APPLIED: %s -> %s", current, new_model)
    return new_model
