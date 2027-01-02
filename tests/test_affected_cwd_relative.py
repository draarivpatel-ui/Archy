"""A changed file typed relative to the current directory is found (#1198).

`archy affected proj proj/pkg/m.py` joined the file onto PATH, looked for
`proj/proj/pkg/m.py`, called the file deleted and selected nothing, exit 0. The
file now resolves where the shell says it is, a name that exists nowhere is
still deleted, and one that exists outside PATH is refused with that reason.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from archy.cli import main
from archy.gitlog import refuse_files_outside, resolve_changed_paths
from archy.mcp_runs import run_affected, run_impact
from tests.git_helpers import git, init_git_repo


@pytest.fixture
def parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`tmp_path` as the cwd, holding project `proj/` and a stray `other.py` beside it."""
    proj = tmp_path / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "tests").mkdir()
    for init in (proj / "pkg" / "__init__.py", proj / "tests" / "__init__.py"):
        init.write_text("", encoding="utf-8")
    (proj / "pkg" / "m.py").write_text("X = 1\n", encoding="utf-8")
    (proj / "tests" / "test_m.py").write_text("from pkg import m\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("Z = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _affected_json(*args: str):
    result = CliRunner().invoke(main, ["affected", *args, "--json"])
    return result, json.loads(result.output) if result.exit_code == 0 else None


def test_the_ticket_command_selects_the_test(parent: Path):
    result, payload = _affected_json("proj", "proj/pkg/m.py")
    assert result.exit_code == 0, result.output
    assert payload["impacted_tests"] == ["tests.test_m"]
    assert payload["deleted"] == []


def test_a_path_relative_to_project_still_works(parent: Path):
    _, payload = _affected_json("proj", "pkg/m.py")
    assert payload["impacted_tests"] == ["tests.test_m"]


def test_a_file_that_exists_nowhere_is_still_deleted(parent: Path):
    _, payload = _affected_json("proj", "proj/pkg/gone.py")
    assert payload["impacted_tests"] == []
    assert payload["deleted"] == ["proj/pkg/gone.py"]


def test_a_file_outside_the_project_is_refused_with_that_reason(parent: Path):
    result = CliRunner().invoke(main, ["affected", "proj", "other.py"])
    assert result.exit_code == 2, result.output
    assert "other.py exists but is outside proj" in result.output
    impact = CliRunner().invoke(main, ["impact", "proj", "--file", "other.py"])
    assert impact.exit_code == 2, impact.output
    assert "exists but is outside" in impact.output


def test_a_piped_list_may_name_files_outside_the_project(parent: Path):
    result = CliRunner().invoke(
        main, ["affected", "proj", "--stdin", "--json"], input="other.py\nproj/pkg/m.py\n"
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["impacted_tests"] == ["tests.test_m"]


def test_resolution_prefers_the_project_over_the_current_directory(parent: Path):
    (parent / "pkg").mkdir()
    (parent / "pkg" / "m.py").write_text("Y = 2\n", encoding="utf-8")
    proj = parent / "proj"
    assert resolve_changed_paths(proj, [Path("pkg/m.py")]) == [proj / "pkg" / "m.py"]


def test_mcp_resolves_and_refuses_the_same_way(parent: Path):
    proj = parent / "proj"
    result = run_affected(proj, files=[Path("proj/pkg/m.py")], depth=None, test_filter=None)
    assert result.model_dump()["impacted_tests"] == ("tests.test_m",)
    with pytest.raises(ValueError, match="exists but is outside"):
        run_affected(proj, files=[Path("other.py")], depth=None, test_filter=None)
    with pytest.raises(ValueError, match="exists but is outside"):
        run_impact(proj, files=[Path("other.py")])


def test_refuse_files_outside_names_the_file_and_the_project(parent: Path):
    with pytest.raises(ValueError, match=r"other\.py exists but is outside proj"):
        refuse_files_outside(Path("proj"), [Path("other.py")])
    refuse_files_outside(Path("proj"), [Path("proj/pkg/m.py"), Path("nope.py")])


def test_a_current_directory_file_outside_the_project_is_not_adopted(parent: Path):
    proj = parent / "proj"
    assert (parent / "other.py").exists(), "the fixture must hold a file outside the project"
    assert resolve_changed_paths(proj, [Path("other.py")]) == [proj / "other.py"]


def test_a_project_file_shadowing_a_current_directory_file_is_not_refused(parent: Path):
    (parent / "proj" / "other.py").write_text("W = 1\n", encoding="utf-8")
    refuse_files_outside(parent / "proj", [Path("other.py")])


def test_a_file_a_run_all_pattern_answers_for_is_not_refused(parent: Path):
    (parent / "proj" / "archy.yaml").write_text(
        "affected:\n  run_all_when_changed:\n    - other.py\n", encoding="utf-8"
    )
    result = CliRunner().invoke(main, ["affected", "proj", "other.py", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["run_all"] is True


def _nested_project(tmp_path: Path) -> Path:
    """A git work tree holding project `proj/`, with one deleted file and one near miss."""
    work = tmp_path / "work"
    work.mkdir()
    init_git_repo(work)
    proj = work / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "pkg" / "coupling.py").write_text("def coupling():\n    return 1\n", encoding="utf-8")
    (proj / "pkg" / "deleted.py").write_text("def deleted():\n    return 2\n", encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "one")
    (proj / "pkg" / "deleted.py").unlink()
    return work


def _payload(*args: str) -> dict:
    result = CliRunner().invoke(main, ["affected", *args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _hinted(payload: dict) -> dict[str, list[str]]:
    return {h["ref"]: h["did_you_mean"] for h in payload["unresolved_hints"]}


def test_a_missing_file_written_from_the_git_root_joins_once_and_hints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = _nested_project(tmp_path)
    monkeypatch.chdir(work)

    payload = _payload("proj", "proj/pkg/couplng.py")

    assert payload["deleted"] == []
    assert payload["unresolved"] == ["proj/pkg/couplng.py"]
    assert _hinted(payload) == {"proj/pkg/couplng.py": ["proj/pkg/coupling.py"]}

    served = run_affected(
        Path("proj"), files=[Path("proj/pkg/couplng.py")], depth=None, test_filter=None
    ).model_dump()
    assert served["unresolved"] == ("proj/pkg/couplng.py",)
    assert served["unresolved_hints"][0]["did_you_mean"] == ("proj/pkg/coupling.py",)


def test_a_missing_file_written_from_a_child_directory_joins_once_and_hints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = _nested_project(tmp_path)
    monkeypatch.chdir(work / "proj" / "pkg")

    payload = _payload("..", "../pkg/couplng.py")

    assert payload["deleted"] == []
    assert payload["unresolved"] == ["../pkg/couplng.py"]
    assert _hinted(payload) == {"../pkg/couplng.py": ["../pkg/coupling.py"]}


def test_a_dotdot_spelling_inside_path_is_not_blocked_by_a_namesake_outside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = _nested_project(tmp_path)
    (work / "pkg").mkdir()
    monkeypatch.chdir(work / "proj" / "pkg")

    payload = _payload("..", "../pkg/couplng.py")

    assert payload["deleted"] == []
    assert payload["unresolved"] == ["../pkg/couplng.py"]
    assert _hinted(payload) == {"../pkg/couplng.py": ["../pkg/coupling.py"]}


def test_a_missing_file_written_relative_to_the_git_root_is_found_from_a_subdirectory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = _nested_project(tmp_path)
    subdir = work / "subdir"
    subdir.mkdir()
    monkeypatch.chdir(subdir)

    payload = _payload("../proj", "proj/pkg/couplng.py")

    missing = str(work / "proj" / "pkg" / "couplng.py")
    hint = str(work / "proj" / "pkg" / "coupling.py")
    assert payload["deleted"] == []
    assert payload["unresolved"] == [missing]
    assert _hinted(payload) == {missing: [hint]}


def test_a_deleted_file_keeps_the_deleted_answer_for_each_way_of_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = _nested_project(tmp_path)
    proj = work / "proj"
    absolute = str(proj / "pkg" / "deleted.py")

    monkeypatch.chdir(work)
    for args, named in [
        (("proj", "pkg/deleted.py"), "proj/pkg/deleted.py"),
        (("proj", "proj/pkg/deleted.py"), "proj/pkg/deleted.py"),
        (("proj", absolute), absolute),
    ]:
        payload = _payload(*args)
        assert payload["deleted"] == [named]
        assert payload["unresolved"] == []

    monkeypatch.chdir(proj / "pkg")
    payload = _payload("..", "../pkg/deleted.py")
    assert payload["deleted"] == ["../pkg/deleted.py"]
    assert payload["unresolved"] == []


def test_a_deleted_file_keeps_the_deleted_answer_when_path_is_the_git_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    parent = tmp_path / "parent"
    root = parent / "rootproj"
    root.mkdir(parents=True)
    init_git_repo(root)
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "deleted.py").write_text("def deleted():\n    return 2\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "one")
    (root / "pkg" / "deleted.py").unlink()
    monkeypatch.chdir(parent)

    payload = _payload("rootproj", "rootproj/pkg/deleted.py")

    assert payload["deleted"] == ["rootproj/pkg/deleted.py"]
    assert payload["unresolved"] == []


@pytest.mark.skipif(os.name == "nt", reason="a directory symlink needs a POSIX fixture")
def test_a_deleted_file_through_a_linked_folder_keeps_the_deleted_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = _nested_project(tmp_path)
    (work / "proj" / "linkpkg").symlink_to("pkg", target_is_directory=True)
    monkeypatch.chdir(work)

    payload = _payload("proj", "proj/linkpkg/deleted.py")

    assert payload["deleted"] == ["proj/linkpkg/deleted.py"]
    assert payload["unresolved"] == []


def test_a_path_relative_name_stays_relative_to_path_from_a_folder_inside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = _nested_project(tmp_path)
    (work / "proj" / "tests").mkdir()
    (work / "proj" / "tests" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.chdir(work / "proj" / "tests")

    payload = _payload("..", "pkg/deleted.py")

    assert payload["deleted"] == ["../pkg/deleted.py"]
    assert payload["unresolved"] == []


def test_a_project_folder_and_package_of_one_name_keep_the_path_relative_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = tmp_path / "work"
    work.mkdir()
    init_git_repo(work)
    project = work / "proj"
    package = project / "proj"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "mod.py").write_text("def mod():\n    return 1\n", encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "one")
    (package / "mod.py").unlink()
    monkeypatch.chdir(project)

    payload = _payload(".", "proj/mod.py")

    assert payload["deleted"] == ["proj/mod.py"]
    assert payload["unresolved"] == []


def test_a_deleted_lock_file_still_selects_the_suite_from_a_folder_inside_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = tmp_path / "work"
    work.mkdir()
    init_git_repo(work)
    project = work / "proj"
    for rel, text in {
        "archy.yaml": "affected:\n  run_all_when_changed:\n    - uv.lock\n",
        "uv.lock": "",
        "pkg/__init__.py": "",
        "pkg/a.py": "x = 1\n",
        "tests/__init__.py": "",
        "tests/test_a.py": "from pkg import a\n",
    }.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "one")
    (project / "uv.lock").unlink()
    monkeypatch.chdir(project / "tests")

    payload = _payload("..", "uv.lock")

    assert payload["run_all"] is True
    assert payload["run_all_matches"] == [{"file": "uv.lock", "pattern": "uv.lock"}]
    assert payload["impacted_tests"] == ["tests.test_a"]
