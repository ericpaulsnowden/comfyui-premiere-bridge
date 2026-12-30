"""The Premiere panel's side of a quick send (PROTOCOL.md §10.7): a clip is
placed only where it replaces nothing, the playhead moves past it, and the
outcome is reported back.

Loads the REAL panel scripts into a Node ``vm`` context against a fake
timeline whose overwrite really does replace what it lands on. What the fake
cannot show is whether Premiere's own readers behave as documented: that is
SPIKES.md's job. Skips when ``node`` is absent.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path(__file__).resolve().parent.parent / "premiere_plugin"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")

_DRIVER = r"""
'use strict';
const vm = require('vm');
const fs = require('fs');
const sources = ['helpers.js', 'connection.js', 'import_recipe.js']
  .map((f) => [f, fs.readFileSync(process.argv[2] + '/' + f, 'utf8')]);

function panel() {
  const sb = {
    console,
    document: { getElementById: () => null, createElement: () => ({}) },
    localStorage: { getItem: () => null, setItem() {} },
    setTimeout: (fn) => setImmediate(fn),
    clearTimeout() {},
  };
  sb.window = sb;
  vm.createContext(sb);
  for (const [name, src] of sources) vm.runInContext(src, sb, { filename: name });
  return sb;
}

/** Tracks are lists of [name, start, end]; an overwrite removes what it covers. */
function timeline({ video, audio, playhead = 10, length = 2, breaks = {} }) {
  const time = (seconds) => ({ seconds });
  const items = (track) => ({
    getTrackItems: async () => {
      if (breaks.read) throw new Error('unreadable');
      return track.map(([, start, end]) => ({
        getStartTime: async () => time(start),
        getEndTime: async () => time(end),
      }));
    },
  });
  const state = { playhead };
  const put = (track, clip) => {
    const kept = track.filter(([, s, e]) => e <= clip[1] || s >= clip[2]);
    track.splice(0, track.length, ...kept, clip);
  };
  const sequence = {
    getPlayerPosition: async () => time(state.playhead),
    setPlayerPosition: async (t) => {
      if (breaks.playhead) throw new Error('no such method');
      state.playhead = t.seconds;
    },
    getVideoTrackCount: async () => video.length,
    getVideoTrack: async (i) => items(video[i]),
    getAudioTrackCount: async () => audio.length,
    getAudioTrack: async (i) => items(audio[i]),
  };
  const project = {
    getActiveSequence: async () => sequence,
    lockedAccess: (fn) => fn(),
    executeTransaction: (cb) => { cb({ addAction: (a) => a() }); return !breaks.edit; },
  };
  const pr = {
    Constants: { TrackItemType: { CLIP: 1 } },
    SequenceEditor: {
      getEditor: async () => ({
        createOverwriteItemAction: (item, at, v, a) => () => {
          if (breaks.edit) return;
          put(video[v], [item, at.seconds, at.seconds + length]);
          put(audio[a], [item, at.seconds, at.seconds + length]);
        },
      }),
    },
  };
  return { pr, project, state, video, audio };
}

async function insert(spec, msg = {}, times = 1) {
  const sb = panel();
  const t = timeline(spec);
  const results = [];
  for (let i = 0; i < times; i += 1) {
    results.push(await sb.insertAtPlayhead(t.pr, t.project, `new${i}`, {
      placement: 'free_tracks', duration_seconds: 2, has_audio: true, ...msg,
    }));
  }
  return { results, video: t.video, audio: t.audio, playhead: t.state.playhead };
}

/** One pr_result through connection.js, with a stand-in recipe or socket. */
async function report(msg, outcome) {
  const sb = panel();
  const sent = [];
  sb.window.cprbHandleResult = async () => outcome;
  const connection = vm.runInContext('cprbConnection', sb);
  connection._socket = { readyState: 1, send: (text) => sent.push(JSON.parse(text)) };
  connection._handleMessage({ type: 'pr_result', path: '/a.mp4', ...msg });
  await new Promise((r) => setImmediate(r));
  return sent;
}

async function hello() {
  const sb = panel();
  const sent = [];
  const connection = vm.runInContext('cprbConnection', sb);
  connection._socket = { readyState: 1, send: (text) => sent.push(JSON.parse(text)) };
  connection._onOpen();
  return sent[0];
}

const SCENARIOS = {
  empty: () => insert({ video: [[], []], audio: [[], []] }),
  twice: () => insert({ video: [[]], audio: [[]] }, {}, 2),
  dialogue: () => insert({ video: [[['shot', 0, 60]], []], audio: [[['talk', 0, 60]], []] }),
  silent: () => insert({ video: [[]], audio: [[['talk', 0, 60]]] }, { has_audio: false }),
  touching: () => insert({ video: [[['before', 0, 10], ['after', 12, 20]]], audio: [[]] }),
  video_taken: () => insert({ video: [[['title', 11, 13]]], audio: [[]] }),
  audio_full: () => insert({ video: [[]], audio: [[['a', 0, 60]], [['b', 11, 12]]] }),
  unknown_length: () => insert({ video: [[['x', 5, 15]]], audio: [[]] }, { duration_seconds: 0 }),
  unreadable: () => insert({ video: [[]], audio: [[]], breaks: { read: true } }),
  refused: () => insert({ video: [[]], audio: [[]], breaks: { edit: true } }),
  playhead_stuck: () => insert({ video: [[]], audio: [[]], breaks: { playhead: true } }, {}, 2),
  node_push: () => insert({ video: [[['old', 0, 60]]], audio: [[['talk', 0, 60]]] }, { placement: undefined }),
  report: () => report({ request_id: 'r1' }, { status: 'bin', detail: 'why' }),
  no_report: () => report({}, { status: 'bin', detail: '' }),
  hello,
};
(async () => {
  const out = {};
  for (const [name, run] of Object.entries(SCENARIOS)) {
    try { out[name] = await run(); } catch (error) { out[name] = { error: String(error.stack) }; }
  }
  process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory) -> dict:
    driver = tmp_path_factory.mktemp("quick_send_js") / "driver.js"
    driver.write_text(_DRIVER, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(driver), str(PANEL)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    errors = {k: v["error"] for k, v in data.items() if isinstance(v, dict) and "error" in v}
    assert not errors, errors
    return data


def _names(track: list) -> list[str]:
    return [clip[0] for clip in track]


def test_an_empty_spot_gets_the_clip_and_the_playhead_moves_to_its_end(out) -> None:
    run = out["empty"]
    assert run["results"] == [{"placed": True, "detail": "V2"}]
    assert run["video"][1] == [["new0", 10, 12]]
    assert run["playhead"] == 12


def test_two_sends_in_a_row_line_up_instead_of_replacing(out) -> None:
    assert out["twice"]["video"][0] == [["new0", 10, 12], ["new1", 12, 14]]


def test_dialogue_on_a1_survives(out) -> None:
    run = out["dialogue"]
    assert run["results"][0]["placed"] is True
    assert _names(run["audio"][0]) == ["talk"]
    assert _names(run["audio"][1]) == ["new0"]


def test_a_silent_clip_needs_no_free_audio_track(out) -> None:
    assert out["silent"]["results"][0]["placed"] is True


def test_clips_that_only_touch_are_not_in_the_way(out) -> None:
    assert _names(out["touching"]["video"][0]) == ["before", "after", "new0"]


@pytest.mark.parametrize(
    ("name", "why"),
    [
        ("video_taken", "V1 already has a clip there"),
        ("audio_full", "Every audio track"),
        ("unknown_length", "V1 already has a clip there"),
        ("unreadable", "could not be read"),
        ("refused", "refused"),
    ],
)
def test_otherwise_nothing_is_replaced_and_the_reason_is_given(out, name, why) -> None:
    run = out[name]
    assert run["results"][0]["placed"] is False
    assert why in run["results"][0]["detail"]
    assert all("new0" not in _names(track) for track in run["video"] + run["audio"])
    assert run["playhead"] == 10


def test_a_playhead_that_will_not_move_never_costs_a_clip(out) -> None:
    run = out["playhead_stuck"]
    assert [r["placed"] for r in run["results"]] == [True, False]
    assert _names(run["video"][0]) == ["new0"]


def test_the_send_to_premiere_node_still_overwrites_at_the_playhead(out) -> None:
    run = out["node_push"]
    assert _names(run["video"][0]) == ["new0"]
    assert run["playhead"] == 10


def test_the_panel_reports_back_only_when_asked(out) -> None:
    assert out["report"] == [
        {"type": "pr_result_done", "request_id": "r1", "status": "bin", "detail": "why"}
    ]
    assert out["no_report"] == []
    assert out["hello"]["features"] == ["quick_send"]
