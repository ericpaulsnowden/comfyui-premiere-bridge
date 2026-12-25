"""Tests for cprb.context._atomic_write (roadmap P0-2: atomic timeline saves).

All three ``PremiereSaveTimeline`` outputs (``.xml``/``.edl``/``.otio``) land
through this helper, so what these tests pin down is the whole point of its
existence: content round-trips exactly, the intermediate temp file NEVER
survives (success or failure), and a failure at any stage -- the data write
itself, or the final rename -- leaves a pre-existing destination
byte-for-byte untouched.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from cprb.context import _atomic_write, replace_into_place
from cprb.nodes_save import collect_clip, write_into_place


def _entries(directory: Path) -> set[str]:
    """Every name in *directory* -- catches any leaked ``.<name>.*.tmp``."""
    return {entry.name for entry in directory.iterdir()}


def test_text_round_trips_and_leaves_no_temp(tmp_path: Path) -> None:
    target = tmp_path / "seq.xml"
    _atomic_write(target, "héllo <timeline/>\n", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "héllo <timeline/>\n"
    assert _entries(tmp_path) == {"seq.xml"}


def test_bytes_round_trip_and_leave_no_temp(tmp_path: Path) -> None:
    target = tmp_path / "blob.bin"
    payload = bytes(range(256))
    _atomic_write(target, payload)
    assert target.read_bytes() == payload
    assert _entries(tmp_path) == {"blob.bin"}


def test_overwrites_existing_target_completely(tmp_path: Path) -> None:
    """A shorter rewrite fully replaces the file -- no stale tail bytes."""
    target = tmp_path / "seq.edl"
    target.write_text("old content, quite long indeed", encoding="utf-8")
    _atomic_write(target, "new", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "new"
    assert _entries(tmp_path) == {"seq.edl"}


def test_creates_missing_parent_directories(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "seq.xml"
    _atomic_write(target, "content", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "content"
    assert _entries(target.parent) == {"seq.xml"}


def test_failed_data_write_keeps_old_content_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure while writing the temp file: old file intact, temp removed."""
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")

    def boom(self: Path, *args: object, **kwargs: object) -> int:
        raise OSError("disk full")

    # Patched AFTER the setup write above; read_text below stays unpatched.
    monkeypatch.setattr(Path, "write_text", boom)
    with pytest.raises(OSError, match="disk full"):
        _atomic_write(target, "new", encoding="utf-8")

    assert target.read_text(encoding="utf-8") == "old"
    assert _entries(tmp_path) == {"seq.xml"}


def test_failed_replace_keeps_old_content_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure at the final rename: old file intact, temp removed."""
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")

    def boom(src: object, dst: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr("cprb.context.os.replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        _atomic_write(target, "new", encoding="utf-8")

    assert target.read_text(encoding="utf-8") == "old"
    assert _entries(tmp_path) == {"seq.xml"}


# --- shares that refuse to rename onto an existing name ---------------------
#
# gvfs/FUSE network mounts (a Linux box with an SMB share mounted through the
# desktop) raise FileExistsError from os.replace when the destination exists,
# although POSIX says rename replaces. A rename to a FREE name does work there.


@pytest.fixture()
def refusing_share(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make os.replace and os.rename refuse an existing destination."""
    real_replace, real_rename = os.replace, os.rename

    def replace(src: object, dst: object) -> None:
        if Path(str(dst)).exists():
            raise FileExistsError(17, "File exists", str(dst))
        real_replace(src, dst)

    def rename(src: object, dst: object) -> None:
        if Path(str(dst)).exists():
            raise FileExistsError(17, "File exists", str(dst))
        real_rename(src, dst)

    monkeypatch.setattr("cprb.context.os.replace", replace)
    monkeypatch.setattr("cprb.context.os.rename", rename)


def test_overwrite_succeeds_on_a_share_that_refuses_replace(
    tmp_path: Path, refusing_share: None
) -> None:
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")

    _atomic_write(target, "new", encoding="utf-8")

    assert target.read_text(encoding="utf-8") == "new"
    assert _entries(tmp_path) == {"seq.xml"}


def test_first_write_is_unaffected_on_a_share_that_refuses_replace(
    tmp_path: Path, refusing_share: None
) -> None:
    target = tmp_path / "seq.xml"

    _atomic_write(target, "new", encoding="utf-8")

    assert target.read_text(encoding="utf-8") == "new"
    assert _entries(tmp_path) == {"seq.xml"}


def test_old_content_comes_back_when_the_new_file_cannot_take_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The share refuses the replace AND then refuses the temp's rename."""
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    real_rename = os.rename

    def replace(src: object, dst: object) -> None:
        raise FileExistsError(17, "File exists", str(dst))

    def rename(src: object, dst: object) -> None:
        if str(src).endswith(".tmp"):
            raise OSError("share went away")
        real_rename(src, dst)

    monkeypatch.setattr("cprb.context.os.replace", replace)
    monkeypatch.setattr("cprb.context.os.rename", rename)
    with pytest.raises(OSError, match="share went away"):
        _atomic_write(target, "new", encoding="utf-8")

    assert target.read_text(encoding="utf-8") == "old"
    assert _entries(tmp_path) == {"seq.xml"}


def test_media_overwrite_succeeds_on_a_share_that_refuses_replace(
    tmp_path: Path, refusing_share: None
) -> None:
    target = tmp_path / "001_video_1.mp4"
    target.write_bytes(b"old clip")

    write_into_place(target, lambda tmp: Path(tmp).write_bytes(b"new clip"))

    assert target.read_bytes() == b"new clip"
    assert _entries(tmp_path) == {"001_video_1.mp4"}


def test_a_failed_move_back_says_where_the_previous_version_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused replace, then the new file AND the move back both fail.

    The previous version cannot be put back, so the error must name the
    sibling it now lives in -- otherwise it is a hidden file nobody knows of.
    """
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    real_rename = os.rename

    def replace(src: object, dst: object) -> None:
        raise FileExistsError(17, "File exists", str(dst))

    def rename(src: object, dst: object) -> None:
        if str(dst) == str(target):
            raise OSError("share went away")
        real_rename(src, dst)

    monkeypatch.setattr("cprb.context.os.replace", replace)
    monkeypatch.setattr("cprb.context.os.rename", rename)
    with pytest.raises(OSError) as raised:
        _atomic_write(target, "new", encoding="utf-8")

    survivors = _entries(tmp_path)
    assert len(survivors) == 1
    kept = tmp_path / survivors.pop()
    assert kept.read_text(encoding="utf-8") == "old"
    assert str(kept) in str(raised.value)


def test_a_previous_version_that_cannot_be_removed_is_reported(
    tmp_path: Path,
    refusing_share: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The save succeeded; a leftover copy must be named, not hidden."""
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    real_unlink = Path.unlink

    def unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self.name.endswith(".bak"):
            raise PermissionError("locked")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    with caplog.at_level("WARNING", logger="cprb"):
        _atomic_write(target, "new", encoding="utf-8")

    assert target.read_text(encoding="utf-8") == "new"
    leftovers = _entries(tmp_path) - {"seq.xml"}
    assert len(leftovers) == 1
    assert str(tmp_path / leftovers.pop()) in caplog.text


posix_modes = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def _write_text(target: Path) -> None:
    _atomic_write(target, "new", encoding="utf-8")


def _write_media(target: Path) -> None:
    write_into_place(target, lambda tmp: Path(tmp).write_bytes(b"new"))


both_writers = pytest.mark.parametrize("save", [_write_text, _write_media])


@both_writers
def test_a_share_that_goes_away_mid_save_still_names_the_backup(
    tmp_path: Path, refusing_share: None, monkeypatch: pytest.MonkeyPatch, save
) -> None:
    """Taking the name, moving back AND removing the temp file all fail."""
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    refusing_rename = os.rename

    def rename(src: object, dst: object) -> None:
        if str(dst) == str(target):
            raise OSError("share went away")
        refusing_rename(src, dst)

    def unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("cleanup failed")

    monkeypatch.setattr("cprb.context.os.rename", rename)
    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(OSError) as raised:
        save(target)

    (backup,) = tmp_path.glob(".cprb-*.bak")
    assert backup.read_text(encoding="utf-8") == "old"
    assert str(backup) in str(raised.value)


@both_writers
def test_a_folder_with_the_files_name_is_left_alone(
    tmp_path: Path, refusing_share: None, save
) -> None:
    folder = tmp_path / "seq.xml"
    folder.mkdir()
    (folder / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError):
        save(folder)

    assert (folder / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert _entries(tmp_path) == {"seq.xml"}


def test_nothing_is_moved_when_the_share_cannot_say_whether_it_is_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path.is_dir() answers False to a failed lookup on Python 3.14."""
    folder = tmp_path / "seq.xml"
    folder.mkdir()
    (folder / "keep.txt").write_text("keep", encoding="utf-8")
    finished = tmp_path / "new.tmp"
    finished.write_text("new", encoding="utf-8")
    real_stat = os.stat

    def failing_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if str(path) == str(folder):
            raise OSError(5, "Input/output error")
        return real_stat(path, *args, **kwargs)

    def replace(src: object, dst: object) -> None:
        monkeypatch.setattr(os, "stat", failing_stat)
        raise FileExistsError(17, "File exists", str(dst))

    monkeypatch.setattr("cprb.context.os.replace", replace)
    with pytest.raises(OSError):
        replace_into_place(finished, folder)
    monkeypatch.setattr(os, "stat", real_stat)

    assert (folder / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert _entries(tmp_path) == {"seq.xml", "new.tmp"}


@posix_modes
@both_writers
@pytest.mark.parametrize("mode", [0o644, 0o664, 0o600, 0o444])
def test_a_save_keeps_the_files_permissions(tmp_path: Path, save, mode: int) -> None:
    """A private (0600) temp file taking the target's name locked every other
    user of a share out of a timeline after one save."""
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    target.chmod(mode)

    save(target)

    assert target.read_bytes() == b"new"
    assert _mode(target) == mode
    assert _entries(tmp_path) == {"seq.xml"}


@posix_modes
@both_writers
def test_a_new_file_gets_the_ordinary_permissions(tmp_path: Path, save) -> None:
    ordinary = tmp_path / "ordinary.txt"
    ordinary.write_text("x", encoding="utf-8")

    save(tmp_path / "seq.xml")

    assert _mode(tmp_path / "seq.xml") == _mode(ordinary)


@posix_modes
def test_permissions_survive_a_share_that_refuses_replace(
    tmp_path: Path, refusing_share: None
) -> None:
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o664)

    _write_text(target)

    assert _mode(target) == 0o664


@posix_modes
@both_writers
def test_a_private_file_stays_private_where_chmod_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, save
) -> None:
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o600)

    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("cprb.context.os.chmod", refuse)
    save(target)

    assert target.read_bytes() == b"new"
    assert _mode(target) == 0o600


@posix_modes
def test_collecting_a_read_only_clip_twice_works(tmp_path: Path) -> None:
    """Locked footage: the collected copy is read-only too, and
    saving the same timeline again must still replace it."""
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"clip")
    source.chmod(0o444)
    target = tmp_path / "001_clip.mp4"

    for _ in range(2):
        collect_clip(source, target)

    assert target.read_bytes() == b"clip"
    assert _entries(tmp_path) == {"clip.mp4", "001_clip.mp4"}


@posix_modes
def test_a_collected_clip_follows_its_sources_permissions(tmp_path: Path) -> None:
    """...also when an earlier copy, made while the source was readable by
    everyone, is replaced."""
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"clip")
    target = tmp_path / "001_clip.mp4"

    for mode in (0o644, 0o600, 0o664):
        source.chmod(mode)
        collect_clip(source, target)
        assert _mode(target) == mode


@posix_modes
def test_a_private_clip_is_private_while_it_is_being_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"clip")
    source.chmod(0o600)
    during: list[int] = []
    real_copyfile = shutil.copyfile

    def copyfile(src: object, dst: object, **kwargs: object) -> object:
        during.append(_mode(Path(str(dst))))
        return real_copyfile(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copyfile", copyfile)
    collect_clip(source, tmp_path / "001_clip.mp4")

    assert during == [0o600]


@posix_modes
def test_collecting_works_where_chmod_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"clip")

    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", refuse)
    collect_clip(source, tmp_path / "001_clip.mp4")

    assert (tmp_path / "001_clip.mp4").read_bytes() == b"clip"


@posix_modes
@both_writers
def test_a_save_keeps_the_files_group(tmp_path: Path, save) -> None:
    """New files here get another group than the target has (a shared folder
    without setgid): the save hands the replacement to the target's group."""
    target = tmp_path / "seq.xml"
    target.write_text("old", encoding="utf-8")
    ours = target.stat().st_gid
    other = next((g for g in os.getgroups() if g != ours), None)
    if other is None:
        pytest.skip("this account is in one group only")
    os.chown(target, -1, other)
    target.chmod(0o640)

    save(target)

    assert (target.stat().st_gid, _mode(target)) == (other, 0o640)
