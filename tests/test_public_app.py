"""Exercise the public boundary without charging a model account."""

import asyncio
import json
import threading

import pytest
from fastapi.testclient import TestClient

from clauseguard import public_app as public
from clauseguard.autonomous import AutonomousWorkspace
from clauseguard.inputs import load_bundle


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("CG_DATA", str(tmp_path))
    monkeypatch.setenv("CG_ORIGIN", "https://testserver")
    monkeypatch.delenv("CG_INGRESS", raising=False)
    with TestClient(
        public.create_app(),
        base_url="https://testserver",
        headers={"Origin": "https://testserver", "X-ClauseGuard": "1"},
    ) as client:
        client.get("/api/state")
        yield client


def sample():
    return {
        "name": "order",
        "files": [{"path": "orders.py", "content": "amount=0"}],
        "document": {"title": "policy", "version": "1", "text": "扣除预付金额。"},
    }


def test_static_snapshot_preserves_large_scope_and_pages(tmp_path):
    body = sample()
    body["files"] = [
        {
            "path": f"packages/example/src/component_{i:04d}.py",
            "content": "# line\n" * 1500,
        }
        for i in range(900)
    ]
    body["document"]["text"] = "\n".join(f"# 条款 {i}\n内容" for i in range(50))
    preview = public.prepare(body, tmp_path)
    assert len(preview["clauses"]) == 50
    bundle = load_bundle(tmp_path / preview["case"] / "bundle.json")
    ws = AutonomousWorkspace(preview["case"], tmp_path / "run", bundle=bundle)
    ws.prepare()
    first = ws.list_files()
    assert not ws.execution_enabled
    assert first["files"] + ws.list_files(offset=first["next_offset"])[
        "files"
    ] == sorted([*bundle["files"], "standard.json"])


def test_inputs_and_quotas(site):
    assert (
        site.post("/api/prepare", json={**sample(), "project_test": {}}).status_code
        == 400
    )
    assert (
        site.post(
            "/api/prepare", json=sample(), headers={"Origin": "https://example.org"}
        ).status_code
        == 403
    )
    assert site.get("/api/projects").status_code == 404
    for slug in public.EXAMPLES:
        path = "/api/examples/" + slug + "/"
        report = site.get(path + "report.json").json()
        assert report["agent"]["completed"] and report["timeline"]
        assert (
            site.get(path + "input").json()["document"]["text"]
            == report["standard"]["document"]["text"]
        )

    def quota(*args):
        return site.portal.call(site.app.state.queue.quota, *args)

    for _ in range(public.DAILY):
        quota("visitor", "network", "example-key")
    with pytest.raises(public.HTTPException) as e:
        quota("another", "network", "example-key")
    assert e.value.status_code == 429 and quota("another", "network") == public.DAILY


def test_queue_is_serial_and_scoped_to_visitor(site, monkeypatch):
    started, release, second = threading.Event(), threading.Event(), threading.Event()
    calls = []

    async def worker(root, module, data, timeout):
        assert module == "public_worker"
        calls.append(json.loads(data)["model"])
        if len(calls) == 1:
            started.set()
            assert await asyncio.to_thread(release.wait, 5)
        else:
            second.set()
            await asyncio.Event().wait()
        (root / "result").mkdir()
        for name in public.EXPORTS:
            (root / "result" / name).write_text("first result")
        return 0, None

    monkeypatch.setattr(public, "child", worker)

    def submit(model):
        digest = site.post("/api/prepare", json=sample()).json()["digest"]
        payload = {
            "provider": next(iter(public.PROVIDERS)),
            "key": "example-key",
            "model": model,
            "consent": True,
        }
        assert (
            site.post("/api/start", json=dict(payload, digest="stale")).status_code
            == 409
        )
        assert (
            site.post("/api/start", json=dict(payload, digest=digest)).status_code
            == 200
        )

    one = site.cookies.get(public.COOKIE)
    submit("first")
    assert started.wait(4)
    site.cookies.clear()
    site.get("/api/state")
    submit("second")
    assert site.get("/api/state").json()["position"] == 1 and calls == ["first"]
    release.set()
    assert second.wait(4)
    assert site.get("/api/result/report.json").status_code == 404
    assert site.post("/api/clear").is_success
    site.cookies.clear()
    site.cookies.set(public.COOKIE, one)
    assert site.get("/api/result/report.json").text == "first result"
    assert site.post("/api/clear").is_success
    assert site.get("/api/result/report.json").status_code == 404
