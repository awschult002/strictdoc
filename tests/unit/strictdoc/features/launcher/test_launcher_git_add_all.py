"""
Tests for the Git Add All action of the launcher.

Commit runs "git commit -a", which skips untracked files. Git Add All runs
"git add -A", so a new file is staged and the next commit includes it.

@relation(SDOC-LLR-238, scope=file)
"""

import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, List, Tuple

import pytest

pytest.importorskip("tkinter")

from strictdoc.features.launcher import git_action


class _FakeLauncher:
    def __init__(self, workspace_dir: str) -> None:
        self.workspace_dir = workspace_dir
        self.statuses: List[str] = []
        self.log: List[str] = []
        self.reported = threading.Event()
        self._callbacks: List[Callable[[], None]] = []

    def _ensure_workspace(self) -> bool:
        return True

    def set_status(self, text: str) -> None:
        self.statuses.append(text)

    def _append_log(self, text: str) -> None:
        self.log.append(text)

    def after(self, _ms: int, fn: Callable[[], None]) -> None:
        # Called from the real worker thread; hand the UI callback back to
        # the test thread instead of running Tk code off the main thread.
        self._callbacks.append(fn)
        self.reported.set()

    def wait_for_report(self) -> None:
        assert self.reported.wait(timeout=60), "git worker timed out"
        for fn in self._callbacks:
            fn()
        self._callbacks.clear()
        self.reported.clear()


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return completed.stdout


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("LC_ALL", "C")

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "file.txt").write_text("hello\n")
    _git(repo, "add", "file.txt")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


@pytest.fixture
def dialogs(
    monkeypatch: pytest.MonkeyPatch,
) -> Tuple[List[Tuple[Any, ...]], List[Tuple[Any, ...]]]:
    errors: List[Tuple[Any, ...]] = []
    infos: List[Tuple[Any, ...]] = []
    monkeypatch.setattr(
        git_action.messagebox, "showerror", lambda *a, **_k: errors.append(a)
    )
    monkeypatch.setattr(
        git_action.messagebox, "showinfo", lambda *a, **_k: infos.append(a)
    )
    monkeypatch.setattr(
        git_action.simpledialog, "askstring", lambda *_a, **_k: "Add new file"
    )
    return errors, infos


def test_add_all_stages_new_and_deleted_files(
    repo: Path, dialogs: Tuple[List[Tuple[Any, ...]], List[Tuple[Any, ...]]]
) -> None:
    errors, _infos = dialogs
    (repo / "new.sdoc").write_text("new\n")
    (repo / "file.txt").unlink()

    launcher = _FakeLauncher(str(repo))
    git_action._git_add_all(launcher)
    launcher.wait_for_report()

    assert errors == []
    assert "Git add all completed." in launcher.statuses
    assert "[GIT ADD ALL] git add -A\n" in launcher.log
    staged = _git(repo, "diff", "--cached", "--name-status")
    assert "A\tnew.sdoc" in staged
    assert "D\tfile.txt" in staged


@pytest.mark.usefixtures("dialogs")
def test_commit_alone_skips_a_new_file(repo: Path) -> None:
    (repo / "new.sdoc").write_text("new\n")

    launcher = _FakeLauncher(str(repo))
    git_action._git_commit(launcher)
    launcher.wait_for_report()

    assert "new.sdoc" not in _git(repo, "show", "--name-only", "HEAD")
    assert "?? new.sdoc" in _git(repo, "status", "--porcelain")


def test_add_all_then_commit_commits_a_new_file(
    repo: Path, dialogs: Tuple[List[Tuple[Any, ...]], List[Tuple[Any, ...]]]
) -> None:
    errors, _infos = dialogs
    (repo / "new.sdoc").write_text("new\n")

    launcher = _FakeLauncher(str(repo))
    git_action._git_add_all(launcher)
    launcher.wait_for_report()
    git_action._git_commit(launcher)
    launcher.wait_for_report()

    assert errors == []
    assert "Git commit completed." in launcher.statuses
    committed = _git(repo, "show", "--name-only", "--format=", "HEAD")
    assert committed.split() == ["new.sdoc"]
    assert _git(repo, "status", "--porcelain") == ""
