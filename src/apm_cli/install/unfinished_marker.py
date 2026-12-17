"""The project-local mark of an install whose journal is not settled yet (#6383).

An install writes its crash journals (the manifest record and the deploy store)
under APM home. Before it writes the first one, it creates this marker in the
workspace's ``apm_modules`` folder, durably. It removes the marker only once no
journal of that workspace is left. A reader stats the marker before it reads APM
home, so a clean project costs one stat and no APM-home path: ``apm list`` in CI
reads the project only (``list.ci_isolation``). A crash leaves the marker behind:
the reader then reads APM home, and the next install clears it.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
from collections.abc import Callable
from pathlib import Path

MARKER = ".apm-install-unfinished"

# The ``apm_modules`` folders this process created for a marker: clear() removes such
# a folder again once it is empty, so a project that had none keeps none.
_CREATED: set[Path] = set()


def marker_path(workspace: Path) -> Path:
    """Where *workspace*'s marker lives; ``apm_modules`` is never tracked."""
    return Path(os.path.abspath(workspace)) / "apm_modules" / MARKER


def marked(workspace: Path) -> bool:
    """Whether an install of *workspace* may have left a journal: one stat."""
    return os.path.lexists(marker_path(workspace))


def mark(workspace: Path, record: Path | None = None) -> None:
    """Create *workspace*'s marker before any journal of it reaches APM home.

    *record* is a manifest record keyed by another folder (a ``--root`` source, or the
    folder a linked apm.yml names): the marker lists it, so this folder's readers and
    install still find it when its bytes cannot be read (#6649).

    The folder entries are flushed before the journal write: the parent's entry for
    every folder this call creates (``apm_modules``), then the file, then its entry
    in ``apm_modules``. A crash therefore never keeps a journal and loses its marker,
    and a flush that fails stops the journal from being written. Cost: one directory
    flush more per folder created (the first install), plus one per marker.
    """
    path = marker_path(workspace)
    missing, folder = [], path.parent
    while not folder.exists():
        missing.append(folder)
        folder = folder.parent
    if missing:
        path.parent.mkdir(parents=True)
        _CREATED.add(path.parent)
        for created in reversed(missing):  # each new folder's entry in its parent
            _fsync_dir(created.parent)
    else:  # resolution may have made apm_modules earlier in this run, unflushed
        _fsync_dir(path.parent.parent)
    fd = _open_marker(path)
    try:
        if record is not None:
            os.write(fd, f"{os.path.abspath(record)}\n".encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


class MarkerLinkRefused(OSError):
    """A link sits at the marker path: the install never writes its marker through it."""


def _open_marker(path: Path) -> int:
    """Open the marker to append, refusing a link planted at *path* by name.

    ``apm_modules`` sits in the working tree, so a cloned repository can carry a
    link there that would redirect this write. ``O_NOFOLLOW`` refuses it; Windows
    has none, so there the path is checked first.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        if not getattr(os, "O_NOFOLLOW", 0) and os.path.islink(path):
            raise OSError(errno.ELOOP, "a link")
        return os.open(path, flags, 0o644)  # sealed-source-exempt: APM's own install marker
    except OSError as exc:
        if isinstance(exc, MarkerLinkRefused) or not os.path.islink(path):
            raise
        raise MarkerLinkRefused(
            f"{path} is a link; APM never writes its install marker through one. "
            f"Remove the link at {path} and run the command again."
        ) from None


def listed(workspace: Path) -> list[Path]:
    """The records *workspace*'s marker lists (see :func:`mark`); read only once marked."""
    try:
        marker = marker_path(workspace)
        text = marker.read_text("utf-8", "replace")  # sealed-source-exempt: APM's install marker
    except OSError:
        return []
    return [Path(line) for line in dict.fromkeys(text.splitlines()) if line]


def torn_records(workspace: Path) -> list[Path]:
    """The records *workspace*'s marker lists whose bytes do not decode or parse: torn
    writes no record names this folder by any more (#6649). Never a trust failure."""
    torn = []
    for path in listed(workspace):
        try:
            if not path.is_symlink():
                data = path.read_bytes()  # sealed-source-exempt: a listed journal record
                json.loads(data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            torn.append(path)
        except (OSError, RecursionError):
            pass  # gone, unreadable or nested too deeply: replay refuses those itself
    return torn


def clear(workspace: Path, journals_left: Callable[[], bool]) -> None:
    """Remove *workspace*'s marker once *journals_left* finds none of its journals.

    Two journals of one install (the record and the deploy store) settle one
    after the other: the first leaves the marker for the second. An ``apm_modules``
    folder the marker created is removed too, when it is empty.
    """
    if journals_left() or not _removals_flushed():
        return  # a marker kept for nothing costs a reader one APM-home read, no more
    path = marker_path(workspace)
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    if path.parent in _CREATED:
        _CREATED.discard(path.parent)
        with contextlib.suppress(OSError):
            path.parent.rmdir()  # only when empty; never a folder this run did not create


def _removals_flushed() -> bool:
    """Flush APM home's journal folder, then its entry, so no journal removed before the
    marker comes back after a crash: the marker may go only once that is on disk.
    Cost: two directory flushes per settled install."""
    from apm_cli.core.scope import get_apm_home

    snapshots = get_apm_home() / "install-snapshots"
    try:
        for folder in (snapshots, snapshots.parent):  # a removed snapshots folder: its parent
            if folder.is_dir():
                _fsync_dir(folder)
    except OSError:
        return False
    return True


# A filesystem that cannot flush a directory says so; any other error is real.
_UNSUPPORTED = {errno.EINVAL, getattr(errno, "ENOTSUP", errno.EINVAL)}
_UNSUPPORTED.add(getattr(errno, "EOPNOTSUPP", errno.EINVAL))


def _fsync_dir(folder: Path) -> None:
    if os.name == "nt":
        return  # Windows has no directory handle to flush; NTFS journals the entry
    fd = os.open(folder, os.O_RDONLY)  # sealed-source-exempt: a folder, flushed not read
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise
    finally:
        os.close(fd)
