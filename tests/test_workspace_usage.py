from local_studio.model_router import ModelRouter
from local_studio.operations import record, snapshot


def test_workspace_usage(tmp_path, monkeypatch):
    directory = tmp_path / "studio_data"
    directory.mkdir()
    record(directory, "demo", {"prompt_tokens": 1000, "completion_tokens": 2000})
    record(directory, "demo", None)
    monkeypatch.setenv("MF_PRICES", '{"demo":[1,2]}')
    assert snapshot(tmp_path)["usage"] == [
        {
            "model": "demo",
            "calls": 2,
            "input": 1000,
            "output": 2000,
            "unknown": 1,
            "usd": 0.005,
        }
    ]
    monkeypatch.setenv("MF_PRICES", "bad")
    assert snapshot(tmp_path)["usage"][0]["usd"] is None
    assert snapshot(directory)["usage"] == []


def test_router_tracks_success(tmp_path, monkeypatch):
    directory = tmp_path / "studio_data"
    directory.mkdir()
    router = ModelRouter(state_file=directory / "router.json")
    monkeypatch.setattr(
        router,
        "_order",
        lambda route: [
            ({"source": "s", "model": "demo"}, {"provider": "openai", "name": "demo"})
        ],
    )
    from local_studio.model_router import _SourceState

    router._states["s"] = _SourceState()
    monkeypatch.setattr(
        router,
        "_call_openai",
        lambda *args: (
            None,
            200,
            {"usage": {"prompt_tokens": 2, "completion_tokens": 3}},
            None,
        ),
    )
    assert router.complete("default", {})[0] == 200
    assert snapshot(tmp_path)["usage"][0]["output"] == 3
