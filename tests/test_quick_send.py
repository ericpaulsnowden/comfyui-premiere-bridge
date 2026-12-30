"""Quick send (PROTOCOL.md §10.7): `POST /cprb/send_media` → panel → report.

Drives the real route and the real `/cprb/ws` socket; the panel is this test.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from aiohttp import web

from cprb import nodes_send, quick_send
from cprb import routes as cprb_routes
from cprb.context import BridgeContext
from cprb.probe import MediaInfo, ProbeError
from cprb.routes import build_routes


@pytest.fixture(autouse=True)
def _reset_plugin_slot():
    cprb_routes._connection = None
    yield
    cprb_routes._connection = None


@pytest.fixture(autouse=True)
def _probe(monkeypatch: pytest.MonkeyPatch):
    """Files here are placeholders, not real media."""
    monkeypatch.setattr(
        "cprb.probe.probe_media",
        lambda _path: MediaInfo(48, 24.0, 320, 240, 2.0, has_audio=False),
    )


@pytest.fixture
async def client(context: BridgeContext, aiohttp_client):
    app = web.Application()
    app.add_routes(build_routes(context))
    return await aiohttp_client(app)


def _clip(root: Path, name: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"clip")
    return path


async def _connect(client, features=("quick_send",)):
    ws = await client.ws_connect("/cprb/ws")
    hello = {"type": "hello", "plugin_version": "t"}
    if features is not None:
        hello["features"] = list(features)
    await ws.send_json(hello)
    await ws.receive_json()
    await ws.send_json({"type": "ready"})
    for _ in range(400):
        if cprb_routes._connection is not None and cprb_routes._connection.ready:
            return ws
        await asyncio.sleep(0.005)
    raise AssertionError("the panel never became ready")


def _post(client, *items):
    return asyncio.ensure_future(client.post("/cprb/send_media", json={"items": list(items)}))


# --------------------------------------------------------------- the round trip


async def test_the_panels_report_is_the_answer(client, context: BridgeContext) -> None:
    clip = _clip(context.output_dir, "video/a.mp4")
    ws = await _connect(client)
    request = _post(client, {"filename": "a.mp4", "subfolder": "video", "type": "output"})
    push = await ws.receive_json()

    assert push["type"] == "pr_result"
    assert push["path"] == str(clip)
    assert push["insert_at_playhead"] is True
    assert push["placement"] == "free_tracks"
    assert push["duration_seconds"] == 2.0
    assert push["has_audio"] is False
    assert not request.done()  # still waiting for Premiere, not claiming success

    await ws.send_json(
        {
            "type": "pr_result_done",
            "request_id": push["request_id"],
            "status": "bin",
            "detail": "V2 already has a clip there.",
        }
    )
    body = await (await request).json()
    assert body["results"] == [
        {
            "filename": "a.mp4",
            "path": str(clip),
            "status": "bin",
            "detail": "V2 already has a clip there.",
        }
    ]
    await ws.close()


async def test_several_clips_go_in_order_one_after_the_other(
    client, context: BridgeContext
) -> None:
    for name in ("b.mp4", "a.mp4"):
        _clip(context.output_dir, name)
    ws = await _connect(client)
    request = _post(client, {"filename": "b.mp4"}, {"filename": "a.mp4"})
    seen = []
    for _ in range(2):
        push = await ws.receive_json()
        seen.append(Path(push["path"]).name)
        # The next clip needs the playhead this one moved, so it must not be
        # on the wire before this one is reported.
        with pytest.raises(asyncio.TimeoutError):
            await ws.receive(timeout=0.05)
        await ws.send_json(
            {"type": "pr_result_done", "request_id": push["request_id"], "status": "timeline"}
        )
    assert seen == ["b.mp4", "a.mp4"]
    body = await (await request).json()
    assert [r["status"] for r in body["results"]] == ["timeline", "timeline"]
    await ws.close()


async def test_a_silent_panel_is_unconfirmed_never_success(
    client, context: BridgeContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cprb_routes, "_RESULT_REPORT_TIMEOUT_SECONDS", 0.05)
    _clip(context.output_dir, "a.mp4")
    ws = await _connect(client)
    body = await (await _post(client, {"filename": "a.mp4"})).json()
    assert body["results"][0]["status"] == "unconfirmed"
    assert cprb_routes._connection.awaiting == {}
    # A late report must not break the connection.
    push = await ws.receive_json()
    await ws.send_json(
        {"type": "pr_result_done", "request_id": push["request_id"], "status": "timeline"}
    )
    await asyncio.sleep(0.02)
    assert cprb_routes._connection.ready
    await ws.close()


async def test_a_panel_that_disconnects_answers_at_once(client, context: BridgeContext) -> None:
    _clip(context.output_dir, "a.mp4")
    ws = await _connect(client)
    request = _post(client, {"filename": "a.mp4"})
    await ws.receive_json()
    await ws.close()
    body = await (await asyncio.wait_for(request, 5)).json()
    assert body["results"][0]["status"] == "unconfirmed"


async def test_an_older_panel_only_gets_a_bin_import(client, context: BridgeContext) -> None:
    """It ignores `placement` and would overwrite the topmost track and A1."""
    _clip(context.output_dir, "a.mp4")
    ws = await _connect(client, features=None)
    request = _post(client, {"filename": "a.mp4"})
    push = await ws.receive_json()
    assert push["insert_at_playhead"] is False
    result = (await (await request).json())["results"][0]
    assert result["status"] == "bin"
    assert "Reload" in result["detail"]
    await ws.close()


# ------------------------------------------------------------------- refusals


async def test_not_connected_is_503(client, context: BridgeContext) -> None:
    _clip(context.output_dir, "a.mp4")
    response = await _post(client, {"filename": "a.mp4"})
    assert response.status == 503


@pytest.mark.parametrize(
    "item",
    [
        {"filename": "../secret.mp4"},
        {"filename": "a.mp4", "subfolder": "../.."},
        {"filename": "/etc/a.mp4"},
        {"filename": "a.mp4", "type": "path"},
        {"filename": "a.png"},
        {"filename": ""},
        {"filename": 3},
        "a.mp4",
    ],
)
async def test_unusable_references_are_400(client, context: BridgeContext, item) -> None:
    _clip(context.output_dir.parent, "secret.mp4")
    assert (await _post(client, item)).status == 400


@pytest.mark.parametrize("body", ["{", "[]", "{}", '{"items": []}', '{"items": "a.mp4"}'])
async def test_malformed_bodies_are_400(client, body: str) -> None:
    response = await client.post(
        "/cprb/send_media", data=body, headers={"Content-Type": "application/json"}
    )
    assert response.status == 400


async def test_too_many_items_is_400(client) -> None:
    assert (await _post(client, *[{"filename": "a.mp4"}] * 51)).status == 400


async def test_one_missing_file_sends_none_of_them(client, context: BridgeContext) -> None:
    _clip(context.output_dir, "a.mp4")
    ws = await _connect(client)
    response = await _post(client, {"filename": "a.mp4"}, {"filename": "gone.mp4"})
    assert response.status == 404
    assert "gone.mp4" in json.dumps(await response.json())
    with pytest.raises(asyncio.TimeoutError):
        await ws.receive(timeout=0.05)
    await ws.close()


# ---------------------------------------------------------------- resolving


def test_a_subfolder_linked_to_another_disk_is_allowed(context: BridgeContext, tmp_path) -> None:
    elsewhere = tmp_path / "bigdisk"
    _clip(elsewhere, "a.mp4")
    try:
        (context.output_dir / "video").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")
    path = quick_send.resolve_media_ref(context, {"filename": "a.mp4", "subfolder": "video"})
    assert path == context.output_dir / "video" / "a.mp4"


def test_a_temp_clip_is_copied_so_it_cannot_go_offline(
    context: BridgeContext, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp = tmp_path / "temp"
    _clip(temp, "p.mp4")
    monkeypatch.setattr(nodes_send, "_comfy_temp_dir", lambda: temp.resolve())
    path = quick_send.resolve_media_ref(context, {"filename": "p.mp4", "type": "temp"})
    media = quick_send.prepare_media(context, path)
    assert media.filename == "p.mp4"
    assert media.path.is_relative_to(context.output_dir)
    assert media.path.read_bytes() == b"clip"


def test_an_unprobeable_file_is_still_sent_with_audio_assumed(
    context: BridgeContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(_path):
        raise ProbeError("no")

    monkeypatch.setattr("cprb.probe.probe_media", _fail)
    media = quick_send.prepare_media(context, _clip(context.output_dir, "a.mp4"))
    assert (media.duration_seconds, media.has_audio) == (0.0, True)
