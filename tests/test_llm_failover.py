import pytest

from src.services.llm_probe import failover_active_model, is_model_unavailable_error


class _FakeErr(Exception):
    def __init__(self, msg, status_code=None):
        super().__init__(msg)
        self.status_code = status_code


@pytest.mark.parametrize(
    "exc,expected",
    [
        (_FakeErr("403 forbidden", 403), True),
        (_FakeErr("401 unauthorized", 401), True),
        (
            _FakeErr('This API key is not allowed to use model "ocg/deepseek-v4.1-flash"'),
            True,
        ),
        (_FakeErr("insufficient_quota"), True),
        (_FakeErr("Connection timed out"), False),
    ],
)
def test_is_model_unavailable_error(exc, expected):
    assert is_model_unavailable_error(exc) is expected


def _fake_client(working: set[str]):
    class _Completions:
        async def create(self, model, **_kw):
            if model not in working:
                raise _FakeErr(f'This API key is not allowed to use model "{model}"', 403)

            class _R:
                class _C:
                    message = type("M", (), {"content": "ok"})()

                choices = [_C()]

            return _R()

    class _Chat:
        completions = _Completions()

    return type("C", (), {"chat": _Chat()})()


@pytest.mark.asyncio
async def test_failover_swaps_to_reachable_model_and_persists():
    bot_data = {
        "openai_client": _fake_client({"cc-high"}),
        "active_model_id": "ocg/deepseek-v4.1-flash",
        "available_models": ["cc-high"],
        "settings": None,
    }
    new_model = await failover_active_model(bot_data)
    assert new_model == "cc-high"
    assert bot_data["active_model_id"] == "cc-high"


@pytest.mark.asyncio
async def test_failover_returns_none_when_nothing_works():
    bot_data = {
        "openai_client": _fake_client(set()),
        "active_model_id": "dead-model",
        "available_models": ["also-dead"],
        "settings": None,
    }
    assert await failover_active_model(bot_data) is None
    assert bot_data["active_model_id"] == "dead-model"
