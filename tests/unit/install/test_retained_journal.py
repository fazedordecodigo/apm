"""A kept journal store: one decision, one named line, no APM-home read in CI (#6470)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install.retained_journal import NOTICE, retained_notice, retained_stores

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-outcome.diagnostics_once", "P-LAW-list.ci_isolation"),
]


def _store(parent: Path, name: str, *, marked: bool) -> Path:
    store = parent / name
    store.mkdir(parents=True)
    if marked:
        (store / "RETAINED").write_text("kept\n", encoding="ascii")
    return store


def test_a_renamed_store_and_a_marked_one_are_kept_an_ordinary_journal_is_not(
    tmp_path: Path,
) -> None:
    """Both forms a failed recovery leaves are kept; a replayable journal never is."""
    renamed = _store(tmp_path, "retained-aa", marked=True)
    unrenamed = _store(tmp_path, "deploy-bb", marked=True)
    _store(tmp_path, "deploy-cc", marked=False)
    (tmp_path / "deploy-cc.owner").write_bytes(b"")
    (tmp_path / "retained-link").symlink_to(renamed, target_is_directory=True)

    assert retained_stores(tmp_path) == (unrenamed, renamed)
    assert retained_stores(tmp_path / "missing") == ()


def test_the_notice_names_three_stores_and_counts_beyond_them(tmp_path: Path) -> None:
    stores = [tmp_path / f"retained-{n}" for n in "abcd"]

    three = retained_notice(stores[:3]) or ""
    four = retained_notice(stores) or ""

    assert retained_notice([]) is None
    assert all(str(store) in three for store in stores[:3]), three
    assert f"{stores[0]} and 3 more beside it" in four and str(stores[1]) not in four, four
    assert four.startswith(NOTICE) and "delete the directory yourself" in four
    assert "An interrupted" not in three + four


def test_an_unmarked_reader_in_ci_reads_no_apm_home_path(tmp_path, monkeypatch, capsys) -> None:
    """list.ci_isolation: with a kept store in APM home, an unmarked reader never looks."""
    from apm_cli.cli import _Invocation, _unfinished_advice

    home = tmp_path / "home"
    _store(home / "install-snapshots", "retained-aa", marked=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("APM_HOME", str(home))
    monkeypatch.setenv("CI", "true")
    monkeypatch.chdir(project)
    scanned: list[str] = []
    real_scandir = os.scandir

    def spy(path=".", *args, **kwargs):
        scanned.append(os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", spy)

    advice = _unfinished_advice(_Invocation(("list",), {}), str(project), stops=True)

    assert advice is None
    assert not [path for path in scanned if path.startswith(str(home))], scanned
    assert NOTICE not in capsys.readouterr().err
