"""Dependency-injection seam: everything ComfyUI-specific enters through here.

The rest of ``cprb/`` (timeline writers/parsers, nodes) receives a
:class:`BridgeContext` and never imports ComfyUI modules itself, so the whole
package stays importable — and therefore testable — without ComfyUI. The real
context is built exactly once, in the pack's ``__init__.py``; tests build
fake ones over ``tmp_path``. Same pattern as comfyui-photoshop-bridge's
``cpsb/context.py``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("cprb")

TIMELINES_DIRNAME = "premiere_timelines"

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_name(name: str, fallback: str = "timeline") -> str:
    """*name* reduced to a safe cross-platform directory/file stem.

    Windows-reserved characters and control codes become ``_``; leading and
    trailing dots/spaces (illegal on Windows) are stripped; an empty result
    falls back to *fallback*.
    """
    cleaned = _UNSAFE.sub("_", (name or "").strip()).strip(". ")
    return cleaned or fallback


def output_dir_override_is_valid(output_dir: str) -> bool:
    """True iff *output_dir* is non-empty (after stripping) AND absolute.

    PROTOCOL.md §3.2's bar for :meth:`BridgeContext.resolve_timeline_dir` to
    honor a ``PremiereSaveTimeline.output_dir`` override instead of falling
    back to the default output tree. Exported (not a private ``_``-prefixed
    name) because :func:`output_dir_override_is_rejected` -- and, through
    it, :meth:`~cprb.nodes_save.PremiereSaveTimeline.execute`'s own
    "should I warn about this" check -- shares this exact predicate, so the
    two can never disagree about what counts as acceptable. Platform-
    correct for free: ``Path.is_absolute()`` is evaluated with whatever
    ``Path`` flavor is ambient on the machine actually running this code, so
    a Windows-style ``C:\\...`` override is absolute on a Windows ComfyUI
    host and (correctly) NOT absolute anywhere else, with no extra
    ``os.name`` branching needed here.
    """
    stripped = (output_dir or "").strip()
    return bool(stripped) and Path(stripped).is_absolute()


def output_dir_override_is_rejected(output_dir: str) -> bool:
    """True iff *output_dir* was GIVEN (non-empty after stripping) but is
    NOT :func:`output_dir_override_is_valid` -- PROTOCOL.md §3.2's "reject a
    non-absolute output_dir cleanly" case, which
    :class:`~cprb.nodes_save.PremiereSaveTimeline` warns about (server log +
    its own UI summary text) before falling back to the default output
    folder. False for an empty/``None`` override (nothing was given -- the
    ordinary default-output-folder case, never worth a warning) and false
    for a valid one.
    """
    return bool((output_dir or "").strip()) and not output_dir_override_is_valid(output_dir)


def create_temp_beside(dest: Path, name: str, mode_from: Path | None = None) -> Path:
    """Create the empty temp file *name* next to *dest* and return its path.

    Not :func:`tempfile.mkstemp`: its private ``0600`` would become *dest*'s
    mode when the temp file takes its name, locking every other user of a
    network share out of the file. This one starts with the permissions *dest*
    has (and its group, which a shared folder's other users may depend on)
    or, for a new file, the ordinary ones the umask gives -- plus owner
    read/write, so the caller can fill it even when *dest* is read-only.
    *mode_from* is the file to take the mode from instead of *dest*.
    """
    try:
        old = os.stat(dest)
    except FileNotFoundError:
        old = None
    like = old if mode_from is None else os.stat(mode_from)
    mode = 0o666 if like is None else stat.S_IMODE(like.st_mode) | 0o600
    tmp_path = dest.with_name(name)
    os.close(os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode))
    # Always equal on Windows, which has no os.chown.
    if old is not None and os.stat(tmp_path).st_gid != old.st_gid:
        with contextlib.suppress(OSError):  # not a member of that group
            os.chown(tmp_path, -1, old.st_gid)
    return tmp_path


def _keep_permissions(tmp_path: Path, like: Path) -> None:
    """Give the finished *tmp_path* the exact permissions of *like*; if there
    is no such file (a new save) it keeps the ones it has.

    POSIX only: Windows has just a read-only flag, which already makes
    ``os.replace`` refuse and would also stop the temp file being removed.
    """
    if os.name != "posix":
        return
    try:
        mode = stat.S_IMODE(os.stat(like).st_mode)
    except FileNotFoundError:
        return
    with contextlib.suppress(OSError):  # a mount without permissions
        os.chmod(tmp_path, mode)


def replace_into_place(tmp_path: Path, dest: Path, mode_from: Path | None = None) -> None:
    """Move the finished *tmp_path* onto *dest*, replacing what is there.

    ``os.replace`` does this atomically on an ordinary filesystem. gvfs/FUSE
    network mounts (a Linux box with an SMB share mounted through the desktop,
    e.g. ``/run/user/1000/gvfs/smb-share:...``) refuse it with
    ``FileExistsError`` when *dest* exists, although a rename to a FREE name
    works there. So on that error the existing file is moved aside to a
    sibling, the new one takes its name, and the sibling is dropped. If the
    new file cannot take the name, the old one is moved back and the error
    propagates. If even the move back fails, the error names the sibling the
    old version is in; a sibling that cannot be dropped after a successful
    save is logged. The previous version is never deleted before the new one
    has its name. A folder that has *dest*'s name is left alone and the error
    propagates. *dest* keeps its permissions, or gets those of *mode_from*.
    The caller still owns removing *tmp_path* on failure. Same recovery as comfyui-epsnodes'
    ``lora_library.context._replace_over_existing``.
    """
    _keep_permissions(tmp_path, mode_from or dest)
    try:
        os.replace(tmp_path, dest)
        return
    except FileExistsError:
        # Only a file is ever moved aside. Not Path.is_dir(): on Python 3.14 it
        # answers False when the lookup itself fails.
        with contextlib.suppress(FileNotFoundError):
            if stat.S_ISDIR(os.stat(dest).st_mode):
                raise
    aside = dest.with_name(f".cprb-{os.urandom(4).hex()}.bak")
    try:
        os.rename(dest, aside)
    except FileNotFoundError:
        # *dest* vanished since the refusal: the name is free now.
        os.rename(tmp_path, dest)
        return
    try:
        os.rename(tmp_path, dest)
    except BaseException as exc:
        try:
            os.rename(aside, dest)
        except OSError as restore_exc:
            # The previous version is intact but no longer under its name:
            # say where, or it is a hidden file nobody knows to look for.
            raise OSError(
                f"could not save {dest}: {exc}; the previous version is at {aside} "
                f"(moving it back failed: {restore_exc})"
            ) from exc
        raise
    try:
        aside.unlink()
    except OSError as exc:
        logger.warning(
            "cprb: saved %s, but the previous version could not be removed and is "
            "still at %s (%s)",
            dest,
            aside,
            exc,
        )


def _atomic_write(path: Path, data: str | bytes, encoding: str | None = "utf-8") -> None:
    """Write *data* to *path* without ever exposing a partially-written file.

    A plain ``Path.write_text``/``write_bytes`` opens its destination for
    writing IMMEDIATELY, truncating any existing file before the new content
    lands -- so a crash mid-write, or a concurrent reader (Premiere importing
    a timeline the moment it appears on disk, the §7.2 route listing a
    just-created folder), can observe a torn, half-written, or empty file.
    This instead writes to a fresh, uniquely-named temp file in the SAME
    directory as *path* (:func:`create_temp_beside`, rather than in any
    system temp location, guaranteeing the same filesystem so the final step
    is a true atomic rename, never a cross-filesystem copy) and only moves
    it onto *path* (:func:`replace_into_place`) once the write has fully
    returned. Any
    exception along the way leaves a pre-existing *path* byte-for-byte
    untouched, removes the temp file rather than leaving it behind, and
    propagates -- never swallowed. Same shape as comfyui-photoshop-bridge's
    ``cpsb.compose_psd._atomic_save``.

    Content semantics are IDENTICAL to the ``write_text``/``write_bytes``
    calls this replaces, because the temp file is written with those very
    same pathlib methods: ``str`` data goes through ``write_text`` with
    *encoding* (text mode, so default platform newline translation is
    preserved too); ``bytes`` data goes through ``write_bytes`` verbatim,
    with *encoding* ignored.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = create_temp_beside(path, f".{path.name}.{os.urandom(4).hex()}.tmp")
    try:
        if isinstance(data, bytes):
            tmp_path.write_bytes(data)
        else:
            tmp_path.write_text(data, encoding=encoding)
        replace_into_place(tmp_path, path)
    except BaseException:
        # A failed cleanup must not hide the error, which may name the backup.
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


@dataclass
class BridgeContext:
    """Paths for one running cprb instance.

    Args:
        output_dir: ComfyUI's output directory. Everything cprb writes lives
            under ``<output_dir>/premiere_timelines/<name>/`` (PROTOCOL.md
            §2) BY DEFAULT -- ``PremiereSaveTimeline``'s optional
            ``output_dir`` widget (§3.2) can redirect the base; see
            :meth:`resolve_timeline_dir`.
        input_dir: ComfyUI's input directory (upload-relative reads).
        send_event: The frontend-event emitter (``PromptServer.instance.
            send_sync`` in a real run -- thread-safe, so any thread may call
            it; same precedent as comfyui-photoshop-bridge's identically-
            shaped ``CpsbContext.send_event``). PROTOCOL.md §10.4: added now
            so the websocket layer can relay the plugin's ``export_ready``
            message to the browser as a ``cprb.export_ready`` event for M2's
            frontend listener; M1's own node never calls it. Optional, and
            defaults to ``None`` (tests and any pre-existing bare
            ``BridgeContext(output_dir, input_dir)`` construction keep
            working untouched) -- callers must treat ``None`` as "no
            frontend to notify", never an error.
    """

    output_dir: Path
    input_dir: Path
    send_event: Callable[[str, dict], None] | None = None

    def resolve_timeline_dir(self, sequence_name: str, output_dir: str = "") -> Path:
        """``<base>/<sanitized name>/`` — computed, NOT created.

        Split out from :meth:`timeline_dir` because PROTOCOL.md §7.2's
        ``timeline_dir`` route reports whether that folder ``exists`` yet:
        asking the question must not answer it by creating the folder. That
        same route also accepts *output_dir* (query param) so it resolves
        the IDENTICAL effective path :meth:`timeline_dir` would actually
        write to -- this method is the one place both agree.

        PROTOCOL.md §3.2's ``PremiereSaveTimeline.output_dir`` override: when
        *output_dir* :func:`output_dir_override_is_valid` (non-empty,
        absolute), it REPLACES ``self.output_dir`` as the base directly --
        ``<output_dir>/<sanitized name>/``, no ``premiere_timelines`` middle
        folder, since the override already IS the folder the caller chose
        to hold this one sequence's own subfolder (never write straight
        into ITS root, but never re-impose cprb's own default tree shape on
        top of it either). Anything else -- empty, or given but NOT
        absolute -- resolves exactly like omitting it entirely:
        ``self.output_dir/premiere_timelines/<sanitized name>/``. A
        REJECTED (non-empty, non-absolute) override is silently absorbed
        HERE -- warning about it is
        :meth:`~cprb.nodes_save.PremiereSaveTimeline.execute`'s job (via
        :func:`output_dir_override_is_rejected`), never this pure path
        function's.
        """
        if output_dir_override_is_valid(output_dir):
            return Path(output_dir.strip()) / sanitize_name(sequence_name)
        return self.output_dir / TIMELINES_DIRNAME / sanitize_name(sequence_name)

    def timeline_dir(self, sequence_name: str, output_dir: str = "") -> Path:
        """:meth:`resolve_timeline_dir`, created."""
        directory = self.resolve_timeline_dir(sequence_name, output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        return directory
