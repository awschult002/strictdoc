"""
Tests for the Git Commit & Push action of the launcher.

The push must start only after the commit has finished. It runs after a
successful commit and after "nothing to commit", but not after a failed
commit.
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

    def run_next_callback(self) -> None:
        assert self.reported.wait(timeout=60), "git worker timed out"
        self.reported.clear()
        self._callbacks.pop(0)()


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return completed.stdout


def _init_repo(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")


class _Dialogs:
    def __init__(self) -> None:
        self.errors: List[Tuple[Any, ...]] = []
        self.infos: List[Tuple[Any, ...]] = []


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch) -> _Dialogs:
    dialogs = _Dialogs()
    monkeypatch.setattr(
        git_action.messagebox,
        "showerror",
        lambda *a, **_k: dialogs.errors.append(a),
    )
    monkeypatch.setattr(
        git_action.messagebox,
        "showwarning",
        lambda *a, **_k: dialogs.errors.append(a),
    )
    monkeypatch.setattr(
        git_action.messagebox,
        "showinfo",
        lambda *a, **_k: dialogs.infos.append(a),
    )
    monkeypatch.setattr(
        git_action.simpledialog, "askstring", lambda *_a, **_k: "Change file"
    )
    return dialogs


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("LC_ALL", "C")

    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(remote, "init", "-q", "--bare", "-b", "main")

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "file.txt").write_text("hello\n")
    _git(repo, "add", "file.txt")
    _git(repo, "commit", "-q", "-m", "initial")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def _remote_subjects(repo: Path) -> List[str]:
    return _git(repo, "log", "--format=%s", "origin/main").splitlines()


def test_successful_commit_is_pushed(repo: Path, dialogs: _Dialogs) -> None:
    (repo / "file.txt").write_text("changed\n")

    launcher = _FakeLauncher(str(repo))
    git_action._git_commit_and_push(launcher)
    # The commit reports first. The push has not started at this point.
    assert launcher.reported.wait(timeout=60)
    assert "[GIT PUSH] git push\n" not in launcher.log
    launcher.run_next_callback()
    launcher.run_next_callback()

    assert dialogs.errors == []
    assert "Git commit completed." in launcher.statuses
    assert "Git push completed." in launcher.statuses
    _git(repo, "fetch", "-q", "origin")
    assert _remote_subjects(repo)[0] == "Change file"


def test_nothing_to_commit_still_pushes(repo: Path, dialogs: _Dialogs) -> None:
    # A commit that was made earlier but not pushed yet.
    (repo / "file.txt").write_text("changed\n")
    _git(repo, "commit", "-q", "-a", "-m", "local only")

    launcher = _FakeLauncher(str(repo))
    git_action._git_commit_and_push(launcher)
    launcher.run_next_callback()
    launcher.run_next_callback()

    assert dialogs.errors == []
    assert "Git commit completed." in launcher.statuses
    assert "nothing to commit" in "".join(launcher.log)
    assert "Git push completed." in launcher.statuses
    _git(repo, "fetch", "-q", "origin")
    assert _remote_subjects(repo)[0] == "local only"


def test_failed_commit_does_not_push(repo: Path, dialogs: _Dialogs) -> None:
    (repo / "file.txt").write_text("changed\n")
    # A commit that was made earlier but not pushed yet. A push would send it.
    _git(repo, "commit", "-q", "-a", "-m", "local only")
    (repo / "file.txt").write_text("changed again\n")
    # A pre-commit hook that rejects the commit makes the commit fail.
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'rejected by hook'\nexit 1\n")
    hook.chmod(0o755)

    launcher = _FakeLauncher(str(repo))
    git_action._git_commit_and_push(launcher)
    launcher.run_next_callback()

    assert len(dialogs.errors) == 1
    assert "Git commit failed." in launcher.statuses
    assert "[GIT PUSH] git push\n" not in launcher.log
    assert not launcher.reported.wait(timeout=2)
    assert launcher._callbacks == []
    _git(repo, "fetch", "-q", "origin")
    assert "local only" not in _remote_subjects(repo)
