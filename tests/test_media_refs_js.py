"""web/cprb/media_refs.js: which file is the video the user clicked on?
(PROTOCOL.md §10.7). Loads the REAL import-free module under Node via a
data: URL, like ``test_graph_nodes_js.py``. Skips when ``node`` is absent.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from cprb.quick_send import VIDEO_EXTENSIONS

MEDIA_REFS_JS = Path(__file__).resolve().parent.parent / "web" / "cprb" / "media_refs.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")

_DRIVER = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
import('data:text/javascript;base64,' + Buffer.from(src).toString('base64')).then((m) => {
  const out = (filename, subfolder = '', type = 'output') => ({ filename, subfolder, type });
  const root = { id: 'root' };
  root.rootGraph = root;
  const sub = { id: 'sub-uuid', rootGraph: root };
  const outputs = {
    7: { images: [out('root.mp4', 'video')], animated: [true] },
    'sub-uuid:7': { images: [out('inner.mp4')] },
  };
  const video = (src) => ({ src, currentSrc: '', querySelector: () => null });
  const vhs = (params) => ({ id: 9, graph: root, widgets: [{ name: 'videopreview', value: { params } }] });
  process.stdout.write(JSON.stringify({
    extensions: m.VIDEO_EXTENSIONS,
    view: m.refFromUrl('/api/view?filename=a%20b.mp4&type=temp&subfolder=x%2Fy&rand=0.1'),
    absolute: m.refFromUrl('http://localhost:8188/view?filename=a.MP4'),
    vhsUrl: m.refFromUrl('/api/vhs/viewvideo?filename=v.webm&type=output&subfolder='),
    otherUrls: ['blob:http://x/1', '/api/assets/1/content', '/view?filename=a.png', '', null]
      .map(m.refFromUrl),
    vhsOutput: m.refsFromOutput({ gifs: [out('v.mp4'), out('v.mp4'), out('v.gif')] }),
    noVideo: m.refsFromOutput({ images: [out('a.png')], text: ['a.mp4'], animated: [false] }),
    rootNode: m.refsFromNode({ id: 7, graph: root }, outputs),
    subNode: m.refsFromNode({ id: 7, graph: sub }, outputs),
    emptyNode: m.refsFromNode({ id: 8, graph: root }, outputs),
    canvasNode: m.refsFromNode(
      { id: 8, graph: root, videoContainer: { querySelector: () => video('/view?filename=c.mp4&type=input') } }, {}),
    vhsWidget: m.refsFromNode(vhs(out('w.mp4')), {}),
    vhsPath: m.refsFromNode(vhs(out('/anywhere/w.mp4', '', 'path')), {}),
    mislabelled: m.refFromAssetInfo({
      ...out('clip.mp4', '', 'output'), media_url: 'http://h/api/view?filename=clip.mp4&type=input&subfolder=' }),
    hashedUrl: m.refFromAssetInfo({ ...out('clip.mp4', 'video'), media_url: 'http://h/api/assets/1/content' }),
  }));
});
"""


@pytest.fixture(scope="module")
def out() -> dict:
    proc = subprocess.run(
        ["node", "-e", _DRIVER, str(MEDIA_REFS_JS)],
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _ref(filename: str, subfolder: str = "", kind: str = "output") -> dict:
    return {"filename": filename, "subfolder": subfolder, "type": kind}


def test_the_extension_list_matches_the_server(out) -> None:
    assert set(out["extensions"]) == VIDEO_EXTENSIONS


def test_view_urls_name_their_file(out) -> None:
    assert out["view"] == _ref("a b.mp4", "x/y", "temp")
    assert out["absolute"] == _ref("a.MP4")
    assert out["vhsUrl"] == _ref("v.webm")
    assert out["otherUrls"] == [None] * 5


def test_node_outputs_yield_each_video_once(out) -> None:
    assert out["vhsOutput"] == [_ref("v.mp4")]
    assert out["noVideo"] == []


def test_same_node_id_in_a_subgraph_is_a_different_node(out) -> None:
    assert out["rootNode"] == [_ref("root.mp4", "video")]
    assert out["subNode"] == [_ref("inner.mp4")]


def test_nodes_without_an_output_fall_back_to_what_they_display(out) -> None:
    assert out["emptyNode"] == []
    assert out["canvasNode"] == [_ref("c.mp4", kind="input")]
    assert out["vhsWidget"] == [_ref("w.mp4")]


def test_a_file_outside_comfyui_folders_is_not_offered(out) -> None:
    assert out["vhsPath"] == []


def test_an_input_clip_labelled_as_output_resolves_to_the_file_it_plays(out) -> None:
    """ComfyUI labels an input clip among a job's outputs ``type: output``.
    Trusting that would send a same-named file from the output folder."""
    assert out["mislabelled"] == _ref("clip.mp4", kind="input")
    assert out["hashedUrl"] == _ref("clip.mp4", "video")
