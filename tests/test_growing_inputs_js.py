"""PremiereSaveTimeline's growing ``video_N`` inputs while a wire is dropped.

litegraph replaces or moves a wire in two steps: it disconnects the old one,
then connects using the slot position and slot object it looked up BEFORE that.
If the pack removes a socket in between, the wire lands on a neighbouring
widget's input or nowhere. This drives the real ``wireVideoInputGrowth`` under
Node with a stand-in node that connects in that same order (LGraphNode.ts
``connectSlots``/``disconnectInput``/``removeInput``, MovingInputLink.ts).
Skips when ``node`` is not on PATH.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")

_DRIVER = r"""
const path = require('path');
const { pathToFileURL } = require('url');
const root = process.argv[1];

class FakeNode {
  constructor() {
    // Same order as the real node: video_1 first, then the widgets' inputs.
    this.inputs = ['video_1', 'sequence_name', 'fps'].map((name) => ({ name, type: '*', link: null }));
  }
  configure(names) { this.inputs = names.map((name) => ({ name, type: '*', link: null })); }
  addInput(name, type) { this.inputs.push({ name, type, link: null }); }
  removeInput(slot) { this.disconnect(slot); this.inputs.splice(slot, 1); }
  disconnect(slot) {
    const input = this.inputs[slot];
    if (input.link == null) return;
    input.link = null;
    this.onConnectionsChange?.(1, slot, false, null, input);
  }
  connect(input, wire) {
    const slot = this.inputs.indexOf(input);
    if (slot === -1) return;                       // 'connectSlots: input not found'
    if (input.link != null) this.disconnect(slot);
    this.inputs[slot].link = wire;                 // by the position found above
    this.onConnectionsChange?.(1, slot, true, null, input);
  }
  find(name) { return this.inputs.find((input) => input.name === name); }
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

(async () => {
  const { wireVideoInputGrowth } = await import(
    pathToFileURL(path.join(root, 'extensions/pack/cprb/nodes.js')).href);
  const run = async (...steps) => {
    const node = new FakeNode();
    wireVideoInputGrowth(node);
    for (const step of steps) { step(node); await settle(); }
    return Object.fromEntries(node.inputs.map((input) => [input.name, input.link]));
  };
  const wire = (name, id) => (node) => node.connect(node.find(name), id);
  const unplug = (name) => (node) => node.disconnect(node.inputs.indexOf(node.find(name)));
  const move = (from, to) => (node) => {
    const target = node.find(to);
    const id = node.find(from).link;
    node.disconnect(node.inputs.indexOf(node.find(from)));
    node.connect(target, id);
  };
  // Paste: configure with every link cleared, then connect by saved position.
  const paste = (node) => {
    node.configure(['video_1', 'sequence_name', 'fps', 'video_2', 'video_3']);
    if (node.inputs[3]) node.connect(node.inputs[3], 'B');
  };
  const pasteTwo = (node) => {
    node.configure(['video_1', 'sequence_name', 'fps', 'video_2', 'video_3', 'video_4']);
    if (node.inputs[0]) node.connect(node.inputs[0], 'A');
    if (node.inputs[4]) node.connect(node.inputs[4], 'C');
  };
  // In a subgraph litegraph reports the unplug with the SUBGRAPH's slot.
  const unplugInSubgraph = (node) => {
    node.find('video_1').link = null;
    node.onConnectionsChange?.(1, 0, false, null, { name: 'footage' });
  };
  // Two connects in one event, e.g. a script wiring a fresh node.
  const wireTwoAtOnce = (node) => { wire('video_1', 'A')(node); wire('video_2', 'B')(node); };
  process.stdout.write(JSON.stringify({
    paste_two_around_a_gap: await run(pasteTwo),
    unplug_in_subgraph: await run(wire('video_1', 'A'), unplugInSubgraph),
    two_at_once: await run(wireTwoAtOnce),
    paste_after_a_gap: await run(paste),
    fresh: await run(),
    grow: await run(wire('video_1', 'A'), wire('video_2', 'B')),
    unplug_last: await run(wire('video_1', 'A'), unplug('video_1')),
    unplug_middle: await run(wire('video_1', 'A'), wire('video_2', 'B'), unplug('video_1')),
    rewire: await run(wire('video_1', 'A'), unplug('video_1'), wire('video_1', 'B')),
    replace: await run(wire('video_1', 'A'), wire('video_1', 'B')),
    move: await run(wire('video_1', 'A'), move('video_1', 'video_2')),
  }));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, str | None]]:
    root = tmp_path_factory.mktemp("comfy_web")
    (root / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    shutil.copytree(WEB_DIR, root / "extensions" / "pack")
    (root / "scripts").mkdir()
    (root / "scripts" / "app.js").write_text("export const app = {}\n", encoding="utf-8")
    (root / "scripts" / "api.js").write_text("export const api = {}\n", encoding="utf-8")
    proc = subprocess.run(
        ["node", "-e", _DRIVER, str(root)], capture_output=True, encoding="utf-8", timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize(
    ("scenario", "videos"),
    [
        ("fresh", {"video_1": None}),
        ("grow", {"video_1": "A", "video_2": "B", "video_3": None}),
        ("unplug_last", {"video_1": None}),
        ("unplug_middle", {"video_1": None, "video_2": "B", "video_3": None}),
        ("rewire", {"video_1": "B", "video_2": None}),
        ("replace", {"video_1": "B", "video_2": None}),
        ("paste_after_a_gap", {"video_1": None, "video_2": "B", "video_3": None}),
        ("paste_two_around_a_gap", {"video_1": "A", "video_2": None, "video_3": "C", "video_4": None}),
        ("unplug_in_subgraph", {"video_1": None}),
        ("two_at_once", {"video_1": "A", "video_2": "B", "video_3": None}),
        ("move", {"video_1": None, "video_2": "A", "video_3": None}),
    ],
)
def test_the_wire_lands_where_it_was_dropped(outcomes, scenario: str, videos: dict) -> None:
    """...and exactly one spare socket follows the last wired one."""
    assert outcomes[scenario] == {"sequence_name": None, "fps": None, **videos}
