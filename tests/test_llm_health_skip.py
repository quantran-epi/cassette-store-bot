"""The healthcheck must not pay a gateway probe when a real order just proved the model alive."""

import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.bot import app as bot_app
from src.services import llm_probe


def _context(bot_data: dict) -> MagicMock:
    ctx = MagicMock()
    ctx.bot_data = bot_data
    ctx.bot = MagicMock()
    return ctx


class _ProbeCalls:
    def __init__(self) -> None:
        self.n = 0

    async def __call__(self, *args, **kwargs):
        self.n += 1
        return True, "ok"


@pytest.fixture
def probe(monkeypatch):
    calls = _ProbeCalls()
    monkeypatch.setattr(llm_probe, "probe_model_reachability", calls)
    return calls


def test_interval_is_thirty_minutes():
    app = MagicMock()
    job = MagicMock()
    app.job_queue.get_jobs_by_name.return_value = []
    app.job_queue.run_repeating = MagicMock(return_value=job)

    bot_app.schedule_llm_health_job(app)

    kwargs = app.job_queue.run_repeating.call_args.kwargs
    assert kwargs["interval"] == 1800


async def test_recent_successful_order_skips_the_probe(probe):
    ctx = _context(
        {
            "openai_client": MagicMock(),
            "active_model_id": "cc-high",
            "last_llm_ok_at": time.time() - 60,
        }
    )

    await bot_app.llm_health_job_callback(ctx)

    assert probe.n == 0


async def test_stale_success_skips_instead_of_probing_idle_bot(probe):
    """No real order in 25 min = idle: probing then is idle token burn (858 tok/call)."""
    ctx = _context(
        {
            "openai_client": MagicMock(),
            "active_model_id": "cc-high",
            "last_llm_ok_at": time.time() - 3600,
        }
    )

    await bot_app.llm_health_job_callback(ctx)

    assert probe.n == 0


async def test_down_state_probes_even_when_recently_ok(probe):
    ctx = _context(
        {
            "openai_client": MagicMock(),
            "active_model_id": "cc-high",
            "last_llm_ok_at": time.time() - 60,
            "llm_health_down": True,
        }
    )

    await bot_app.llm_health_job_callback(ctx)

    assert probe.n == 1


async def test_successful_extraction_stamps_the_marker(monkeypatch):
    from src.services import extractor as ex

    payload = (
        '{"customer_name":"Chị Lan","customer_phone":"0901234567",'
        '"shipping_address":"Hà Nội","items_text":"2 băng Tuấn Vũ","total_amount":250000}'
    )

    class _Choice:
        message = MagicMock(parsed=None, content=payload)

    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        return_value=MagicMock(choices=[_Choice()])
    )

    bot_data: dict = {}
    result = await ex.extract_order_from_text(client, "cc-high", "x", bot_data=bot_data)

    assert result is not None
    assert bot_data["last_llm_ok_at"] > 0

async def test_no_llm_activity_ever_skips_the_probe(probe):
    """A freshly started idle bot must not probe 9router at all."""
    ctx = _context({"openai_client": MagicMock(), "active_model_id": "cc-high"})

    await bot_app.llm_health_job_callback(ctx)

    assert probe.n == 0

async def test_no_activity_skips_even_when_down(probe):
    """Recovery is probed only once real activity resumes (on-demand failover covers orders)."""
    ctx = _context(
        {
            "openai_client": MagicMock(),
            "active_model_id": "cc-high",
            "llm_health_down": True,
        }
    )

    await bot_app.llm_health_job_callback(ctx)

    assert probe.n == 0

async def test_idle_between_skip_and_idle_windows_skips_the_probe(probe):
    """Regression 2026-12-26: 14:05/14:35/15:05 probes happened 30-100 min after a real order."""
    for minutes in (31, 41, 60, 100):
        ctx = _context(
            {
                "openai_client": MagicMock(),
                "active_model_id": "cc-high",
                "last_llm_ok_at": time.time() - minutes * 60,
            }
        )
        await bot_app.llm_health_job_callback(ctx)

    assert probe.n == 0
