import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
from typing import Any, Callable, List, Optional, Set

ACTION_INIT = "init"
ACTION_CLONE = "clone"
ACTION_PULL = "pull"
ACTION_PUSH = "push"


def _folder_is_empty(folder: str) -> bool:
    # os.scandir() instead of pathlib: tests patch os.name to "nt", and Path()
    # cannot be created then.
    with os.scandir(folder) as entries:
        return next(entries, None) is None


@dataclass(frozen=True)
class GitResult:
    ok: bool
    message: str


def _run_git(git_args: List[str], folder: str) -> GitResult:
    # The launcher has no terminal, so a password prompt would hang git
    # forever. Fail instead and show git's own error text.
    # GCM_INTERACTIVE=never stops the Git Credential Manager sign-in window
    # on Windows but keeps saved logins. BatchMode stops SSH prompts.
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes",
    )
    # A windowed launcher would flash a console window for every git call.
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NO_WINDOW
    try:
        completed = subprocess.run(
            ["git", *git_args],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            creationflags=creationflags,
            check=False,
        )
    except OSError as exc:
        return GitResult(ok=False, message=f"Could not run git: {exc}")
    output = (completed.stdout + completed.stderr).strip()
    return GitResult(ok=completed.returncode == 0, message=output)


def get_git_work_tree_root(folder: str) -> Optional[str]:
    result = _run_git(["rev-parse", "--show-toplevel"], folder)
    if not result.ok or not result.message:
        return None
    return result.message.splitlines()[-1]


def get_available_git_actions(folder: str) -> Set[str]:
    if get_git_work_tree_root(folder) is not None:
        return {ACTION_PULL, ACTION_PUSH}
    actions = {ACTION_INIT}
    if os.path.isdir(folder) and _folder_is_empty(folder):  # noqa: PTH112
        actions.add(ACTION_CLONE)
    return actions


def git_init(folder: str) -> GitResult:
    return _run_git(["init"], folder)


def git_clone(url: str, folder: str) -> GitResult:
    if not os.path.isdir(folder):  # noqa: PTH112
        return GitResult(ok=False, message=f"Folder does not exist: {folder}")
    if not _folder_is_empty(folder):
        return GitResult(
            ok=False,
            message=f"Git clone needs an empty folder. Not empty: {folder}",
        )
    return _run_git(["clone", "--", url, "."], folder)


def _ensure_git_workspace(self: Any) -> bool:
    if not self._ensure_workspace():
        return False

    assert self.workspace_dir is not None
    if get_git_work_tree_root(self.workspace_dir) is None:
        messagebox.showerror(
            "Git repository missing",
            "The selected workspace is not a Git repository.",
        )
        return False

    return True


def _run_git_action(
    self: Any,
    action_name: str,
    git_args: List[str],
    on_success: Optional[Callable[[Any], None]] = None,
) -> None:
    """
    Run a Git command in the current workspace in the background.
    """

    if not _ensure_git_workspace(self):
        return

    assert self.workspace_dir is not None
    workspace_dir = self.workspace_dir
    self.set_status(f"{action_name}...")
    self._append_log(f"[{action_name.upper()}] git {' '.join(git_args)}\n")

    def run_git_action() -> None:
        result = _run_git(git_args, workspace_dir)
        # "Nothing to commit" is not an error for Commit & Push.
        if (
            not result.ok
            and git_args[0] == "commit"
            and "nothing to commit" in result.message
        ):
            result = GitResult(ok=True, message=result.message)
        self.after(0, lambda: _report_and_continue(result))

    def _report_and_continue(result: GitResult) -> None:
        _report(self, action_name, result)
        # A follow-up action, for example the push of "Commit & Push",
        # starts only after this action has finished successfully.
        if on_success is not None and result.ok:
            on_success(self)

    threading.Thread(target=run_git_action, daemon=True).start()


def _git_pull(self: Any) -> None:
    _run_git_action(self, "Git pull", ["pull"])


def _ask_commit_message(self: Any) -> Optional[str]:
    commit_message: Optional[str] = simpledialog.askstring(
        "Git Commit",
        "Enter the commit message:",
        parent=self,
        initialvalue="Update from StrictDoc Launcher",
    )
    if commit_message is None:
        return None

    commit_message = commit_message.strip()
    if not commit_message:
        messagebox.showwarning("Git Commit", "Commit message cannot be empty.")
        return None

    return commit_message


def _git_commit(self: Any) -> None:
    commit_message = _ask_commit_message(self)
    if commit_message is None:
        return

    _run_git_action(
        self,
        "Git commit",
        ["commit", "-a", "-m", commit_message],
    )


def _git_commit_and_push(self: Any) -> None:
    """
    Commit, then push only after the commit has finished successfully.

    "Nothing to commit" counts as success, so the push still runs.
    """

    commit_message = _ask_commit_message(self)
    if commit_message is None:
        return

    _run_git_action(
        self,
        "Git commit",
        ["commit", "-a", "-m", commit_message],
        on_success=_git_push,
    )


def _git_add(self: Any) -> None:
    """
    Ask the user for one file in the workspace and stage it with git add.
    """

    if not _ensure_git_workspace(self):
        return

    assert self.workspace_dir is not None
    workspace_dir = self.workspace_dir
    selected = filedialog.askopenfilename(
        parent=self,
        title="Git Add",
        initialdir=workspace_dir,
    )
    # Cancel returns an empty string. Do nothing then.
    if not selected or not isinstance(selected, str):
        return

    repo_root = get_git_work_tree_root(workspace_dir)
    if repo_root is None:
        return
    # Resolve symlinks, so a link inside the repository that points outside
    # it is rejected too.
    selected_path = Path(selected).resolve()
    root_path = Path(repo_root).resolve()
    if not selected_path.is_relative_to(root_path):
        messagebox.showwarning(
            "Git add",
            "The selected file is outside the Git repository of the "
            f"workspace:\n{selected}",
        )
        return

    _run_git_action(self, "Git add", ["add", "--", str(selected_path)])


def _git_push(self: Any) -> None:
    _run_git_action(self, "Git push", ["push"])


def _report(self: Any, action_name: str, result: GitResult) -> None:
    status = "completed" if result.ok else "failed"
    self.set_status(f"{action_name} {status}.")
    self._append_log(f"[{action_name.upper()}] {status}\n{result.message}\n")
    if result.ok:
        messagebox.showinfo(action_name, f"{action_name} completed.")
    else:
        messagebox.showerror(f"{action_name} failed", result.message)


def _git_init(self: Any) -> None:
    if not self._ensure_workspace():
        return
    _report(self, "Git init", git_init(self.workspace_dir))


def _git_clone(self: Any) -> None:
    if not self._ensure_workspace():
        return
    url = simpledialog.askstring(
        "Git Clone", "Repository URL to clone into this folder:", parent=self
    )
    if url is None or not url.strip():
        return
    workspace_dir = self.workspace_dir
    self.set_status("Git clone...")

    def run_clone() -> None:
        result = git_clone(url.strip(), workspace_dir)
        self.after(0, lambda: _report(self, "Git clone", result))

    threading.Thread(target=run_clone, daemon=True).start()
