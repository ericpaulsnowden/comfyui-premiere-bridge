"""Quick send: a video the ComfyUI page is showing → Premiere (PROTOCOL.md §10.7).

The frontend's "Send to Premiere timeline" menu entry names a file the way
ComfyUI itself does -- ``{filename, subfolder, type}``, the shape of every
node output, asset card and ``/view`` URL. This module turns that into the
absolute path Premiere needs. It never accepts a path from the browser, so
the route built on it can only reach files ComfyUI already serves.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context import BridgeContext

logger = logging.getLogger("cprb")

#: What the menu entry is offered for. ``web/cprb/media_refs.js`` carries the
#: same list (``tests/test_media_refs_js.py`` compares them).
VIDEO_EXTENSIONS = frozenset(
    {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".mxf", ".mpg", ".mpeg"}
)


class MediaRefError(ValueError):
    """The request's media reference is unusable; the message is shown to the user."""


class MediaNotFoundError(MediaRefError):
    """The reference is well formed but no such file exists (HTTP 404)."""


@dataclass
class QuickSendMedia:
    """One file ready to hand to the panel."""

    filename: str
    path: Path
    #: 0.0 when the file could not be probed: "unknown", never "empty".
    duration_seconds: float
    #: True when unknown: the panel then looks for a free audio track, which
    #: is the harmless way to be wrong.
    has_audio: bool


def _media_root(context: BridgeContext, kind: str) -> Path | None:
    from .nodes_send import _comfy_temp_dir

    if kind == "output":
        return context.output_dir
    if kind == "input":
        return context.input_dir
    if kind == "temp":
        return _comfy_temp_dir()
    return None


def resolve_media_ref(context: BridgeContext, ref: Any) -> Path:
    """The existing file *ref* names, inside ComfyUI's output/input/temp folder.

    Containment is checked on the normalized path WITHOUT following symlinks,
    like ComfyUI's own ``/view``: linking an output subfolder to another disk
    is a normal setup, and that link was made by the machine's owner.
    """
    if not isinstance(ref, dict):
        raise MediaRefError("each item must be an object with a filename")
    filename = ref.get("filename")
    subfolder = ref.get("subfolder") or ""
    kind = ref.get("type") or "output"
    if not isinstance(filename, str) or not filename.strip():
        raise MediaRefError("filename is required")
    if not isinstance(subfolder, str) or not isinstance(kind, str):
        raise MediaRefError("subfolder and type must be strings")
    if "\0" in filename or "\0" in subfolder:
        raise MediaRefError("invalid filename")
    if Path(filename).suffix.lower() not in VIDEO_EXTENSIONS:
        raise MediaRefError(f"not a video file: {filename}")
    root = _media_root(context, kind)
    if root is None:
        raise MediaRefError(f"unknown media folder: {kind!r}")
    root = Path(os.path.abspath(root))
    path = Path(os.path.abspath(root / subfolder / filename))
    if path == root or not path.is_relative_to(root):
        raise MediaRefError(f"{filename} is outside ComfyUI's {kind} folder")
    if not path.is_file():
        raise MediaNotFoundError(f"file not found: {path}")
    return path


def prepare_media(context: BridgeContext, path: Path) -> QuickSendMedia:
    """Make *path* safe for Premiere to link, and measure it (blocking).

    §10.5's durability rule applies unchanged: Premiere links media in place,
    so a file in ComfyUI's temp folder is copied out first.
    """
    from .nodes_send import RESULTS_DIRNAME, _copy_out_of_temp
    from .probe import probe_media

    source = path
    copied = _copy_out_of_temp(path, context.output_dir / RESULTS_DIRNAME, path.stem)
    if copied is not None:
        path = copied
    duration, has_audio = 0.0, True
    try:
        info = probe_media(str(path))
        duration, has_audio = info.duration_seconds, info.has_audio
    except Exception:  # unprobed is fine: Premiere is the judge of the file
        logger.warning("cprb quick send: could not probe %s", path, exc_info=True)
    return QuickSendMedia(source.name, path, duration, has_audio)
