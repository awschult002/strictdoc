"""
Tests for the Git Add action of the launcher.

Commit runs "git commit -a", which skips untracked files. Git Add lets the
user select one new file, so the next commit includes it.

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


class _Dialogs:
    def __init__(self) -> None:
        self.picked_file: str = ""
        self.file_dialog_calls: List[dict[str, Any]] = []
        self.errors: List[Tuple[Any, ...]] = []
        self.warnings: List[Tuple[Any, ...]] = []
        self.infos: List[Tuple[Any, ...]] = []

    def askopenfilename(self, **kwargs: Any) -> str:
        self.file_dialog_calls.append(kwargs)
        return self.picked_file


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
def dialogs(monkeypatch: pytest.MonkeyPatch) -> _Dialogs:
    dialogs = _Dialogs()
    monkeypatch.setattr(
        git_action.filedialog, "askopenfilename", dialogs.askopenfilename
    )
    monkeypatch.setattr(
        git_action.messagebox,
        "showerror",
        lambda *a, **_k: dialogs.errors.append(a),
    )
    monkeypatch.setattr(
        git_action.messagebox,
        "showwarning",
        lambda *a, **_k: dialogs.warnings.append(a),
    )
    monkeypatch.setattr(
        git_action.messagebox,
        "showinfo",
        lambda *a, **_k: dialogs.infos.append(a),
    )
    monkeypatch.setattr(
        git_action.simpledialog, "askstring", lambda *_a, **_k: "Add new file"
    )
    return dialogs


def _staged_files(repo: Path) -> List[str]:
    return _git(repo, "diff", "--cached", "--name-only").splitlines()


def test_add_stages_the_selected_file(repo: Path, dialogs: _Dialogs) -> None:
    new_file = repo / "new file.sdoc"
    new_file.write_text("new\n")
    dialogs.picked_file = str(new_file)

    launcher = _FakeLauncher(str(repo))
    git_action._git_add(launcher)
    launcher.wait_for_report()

    assert dialogs.file_dialog_calls[0]["initialdir"] == str(repo)
    assert dialogs.errors == []
    assert "Git add completed." in launcher.statuses
    assert _staged_files(repo) == ["new file.sdoc"]


def test_add_then_commit_commits_a_new_file(
    repo: Path, dialogs: _Dialogs
) -> None:
    new_file = repo / "new.sdoc"
    new_file.write_text("new\n")
    dialogs.picked_file = str(new_file)

    launcher = _FakeLauncher(str(repo))
    git_action._git_add(launcher)
    launcher.wait_for_report()
    git_action._git_commit(launcher)
    launcher.wait_for_report()

    assert dialogs.errors == []
    assert "Git commit completed." in launcher.statuses
    committed = _git(repo, "show", "--name-only", "--format=", "HEAD")
    assert committed.split() == ["new.sdoc"]
    assert _git(repo, "status", "--porcelain") == ""


def test_commit_alone_skips_a_new_file(repo: Path, dialogs: _Dialogs) -> None:
    (repo / "new.sdoc").write_text("new\n")

    launcher = _FakeLauncher(str(repo))
    git_action._git_commit(launcher)
    launcher.wait_for_report()

    assert "new.sdoc" not in _git(repo, "show", "--name-only", "HEAD")
    assert "?? new.sdoc" in _git(repo, "status", "--porcelain")
    assert dialogs.file_dialog_calls == []


def test_cancel_does_nothing(repo: Path, dialogs: _Dialogs) -> None:
    (repo / "new.sdoc").write_text("new\n")
    dialogs.picked_file = ""

    launcher = _FakeLauncher(str(repo))
    git_action._git_add(launcher)

    assert len(dialogs.file_dialog_calls) == 1
    assert launcher.statuses == []
    assert launcher.log == []
    assert dialogs.warnings == []
    assert dialogs.errors == []
    assert _staged_files(repo) == []
    assert "?? new.sdoc" in _git(repo, "status", "--porcelain")


def test_file_outside_the_repository_warns_and_stages_nothing(
    repo: Path, dialogs: _Dialogs, tmp_path: Path
) -> None:
    outside_file = tmp_path / "outside.sdoc"
    outside_file.write_text("outside\n")
    dialogs.picked_file = str(outside_file)

    launcher = _FakeLauncher(str(repo))
    git_action._git_add(launcher)

    assert len(dialogs.warnings) == 1
    assert launcher.statuses == []
    assert _staged_files(repo) == []


def test_symlink_to_a_file_outside_the_repository_is_rejected(
    repo: Path, dialogs: _Dialogs, tmp_path: Path
) -> None:
    outside_file = tmp_path / "outside.sdoc"
    outside_file.write_text("outside\n")
    link = repo / "link.sdoc"
    link.symlink_to(outside_file)
    dialogs.picked_file = str(link)

    launcher = _FakeLauncher(str(repo))
    git_action._git_add(launcher)

    assert len(dialogs.warnings) == 1
    assert _staged_files(repo) == []
