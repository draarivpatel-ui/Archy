"""A changed file typed relative to the current directory is found (#1198).

`archy affected proj proj/pkg/m.py` joined the file onto PATH, looked for
`proj/proj/pkg/m.py`, called the file deleted and selected nothing, exit 0. The
file now resolves where the shell says it is, a name that exists nowhere is
still deleted, and one that exists outside PATH is refused with that reason.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest
from click.testing import CliRunner

from archy.cli import main
from archy.gitlog import refuse_files_outside, resolve_changed_paths
from archy.mcp_runs import run_affected, run_impact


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
    assert payload["deleted"] == ["proj/proj/pkg/gone.py"]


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


def _registry_file(proj: Path) -> None:
    (proj / "pkg" / "registry.py").write_text("x = 1\n", encoding="utf-8")


def test_a_root_relative_typo_is_hinted_without_adopting_another_file(parent: Path):
    _registry_file(parent / "proj")

    _, payload = _affected_json("proj", "proj/pkg/registy.py")

    assert payload["deleted"] == []
    assert payload["unresolved"] == ["proj/proj/pkg/registy.py"]
    assert payload["unresolved_hints"] == [
        {"did_you_mean": ["proj/pkg/registry.py"], "ref": "proj/proj/pkg/registy.py"}
    ]
    assert payload["impacted_tests"] == []


def test_retried_hints_keep_the_input_order(parent: Path):
    _registry_file(parent / "proj")

    _, payload = _affected_json("proj", "proj/pkg/registy.py", "pkg/registr.py")

    assert [h["ref"] for h in payload["unresolved_hints"]] == [
        "proj/proj/pkg/registy.py",
        "proj/pkg/registr.py",
    ]


def test_a_dotdot_typo_is_hinted_without_adopting_another_file(
    parent: Path, monkeypatch: pytest.MonkeyPatch
):
    _registry_file(parent / "proj")
    monkeypatch.chdir(parent / "proj" / "pkg")

    result = CliRunner().invoke(main, ["affected", "..", "../pkg/registy.py", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["deleted"] == []
    assert payload["unresolved"] == ["../../pkg/registy.py"]
    assert payload["unresolved_hints"] == [
        {"did_you_mean": ["../pkg/registry.py"], "ref": "../../pkg/registy.py"}
    ]
    assert payload["impacted_tests"] == []


def _commit_all(repo: Path) -> None:
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one"],
        cwd=repo,
        check=True,
    )


@pytest.mark.parametrize("staged", [False, True])
def test_a_git_deleted_file_is_not_reclassified_by_a_retried_spelling(parent: Path, staged: bool):
    proj = parent / "proj"
    _registry_file(proj)
    gone = proj / "pkg" / "registy.py"
    gone.write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=parent, check=True)
    _commit_all(parent)
    if staged:
        subprocess.run(["git", "rm", "-q", "proj/pkg/registy.py"], cwd=parent, check=True)
    else:
        gone.unlink()

    _, correct = _affected_json("proj", "pkg/registy.py")
    _, rooted = _affected_json("proj", "proj/pkg/registy.py")

    assert correct["deleted"] == []
    assert correct["unresolved"] == ["proj/pkg/registy.py"]
    assert correct["unresolved_hints"] == [
        {"did_you_mean": ["proj/pkg/registry.py"], "ref": "proj/pkg/registy.py"}
    ]
    assert rooted["deleted"] == ["proj/proj/pkg/registy.py"]
    assert rooted["unresolved"] == []
    assert rooted["unresolved_hints"] == []


def test_a_git_deleted_file_in_a_decomposed_folder_is_not_reclassified(parent: Path):
    nfc = unicodedata.normalize("NFC", "café")
    nfd = unicodedata.normalize("NFD", "café")
    project = parent / "myprojectfolder"
    project.mkdir()
    folder = project / nfc
    folder.mkdir()
    (folder / "__init__.py").write_text("", encoding="utf-8")
    (folder / "registry.py").write_text("x = 1\n", encoding="utf-8")
    gone = folder / "registy.py"
    gone.write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=parent, check=True)
    _commit_all(parent)
    try:
        folder.rename(project / nfd)
    except OSError:
        pytest.skip("this file system cannot rename the folder to its decomposed spelling")
    moved = project / nfd / "registy.py"
    if not moved.exists():
        pytest.skip("this file system does not use the decomposed spelling")
    moved.unlink()

    _, payload = _affected_json("myprojectfolder", f"myprojectfolder/{nfd}/registy.py")

    assert payload["deleted"] == [f"myprojectfolder/myprojectfolder/{nfd}/registy.py"]
    assert payload["unresolved"] == []
    assert payload["unresolved_hints"] == []


def test_a_git_deleted_file_is_not_reclassified_toward_a_mirrored_folder(
    parent: Path, monkeypatch: pytest.MonkeyPatch
):
    proj = parent / "proj"
    gone_dir = proj / "pkg" / "sub"
    gone_dir.mkdir()
    mirror_dir = proj / "tests" / "pkg" / "sub"
    mirror_dir.mkdir(parents=True)
    (gone_dir / "__init__.py").write_text("", encoding="utf-8")
    (gone_dir / "modem.py").write_text("x = 2\n", encoding="utf-8")
    for folder in (proj / "tests" / "pkg", mirror_dir):
        (folder / "__init__.py").write_text("", encoding="utf-8")
    (mirror_dir / "model.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=parent, check=True)
    _commit_all(parent)
    shutil.rmtree(gone_dir)
    monkeypatch.chdir(proj / "tests")

    result = CliRunner().invoke(main, ["affected", "..", "pkg/sub/modem.py", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["deleted"] == ["../pkg/sub/modem.py"]
    assert payload["unresolved"] == []
    assert payload["unresolved_hints"] == []
