import asyncio

from app.services import dashboard


def wire(monkeypatch, credentials, rebuilt=True):
    calls = []

    async def alias(token):
        return token

    async def data(token):
        return credentials

    async def nothing(token):
        calls.append("dropped")

    async def rebuild(token, creds):
        calls.append("rebuilt")
        return rebuilt

    async def background(token, creds):
        calls.append("background")

    monkeypatch.setattr(dashboard.token_store, "resolve_alias", alias)
    monkeypatch.setattr(dashboard.token_store, "get_user_data", data)
    monkeypatch.setattr(dashboard, "reroll_seeds", nothing)
    monkeypatch.setattr(dashboard, "redraw", nothing)
    monkeypatch.setattr(dashboard.user_cache, "invalidate_all_user_data", nothing)
    monkeypatch.setattr(dashboard, "refresh_account", rebuild)
    monkeypatch.setattr(dashboard.catalog_updater, "trigger_update", background)
    return calls


def test_refresh_rebuilds_before_it_answers_even_after_the_morning_build(monkeypatch):
    calls = wire(monkeypatch, {"last_updated": "2026-12-18T04:05:00+00:00"})
    assert asyncio.run(dashboard.dashboard_service.refresh("tok")) is True
    assert calls[-1] == "rebuilt" and "background" not in calls


def test_a_failed_rebuild_is_reported(monkeypatch):
    wire(monkeypatch, {"last_updated": None}, rebuilt=False)
    assert asyncio.run(dashboard.dashboard_service.refresh("tok")) is False


def test_an_unknown_token_is_none(monkeypatch):
    wire(monkeypatch, None)
    assert asyncio.run(dashboard.dashboard_service.refresh("tok")) is None
