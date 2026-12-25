"""Git Worktree isolation manager for safe parallel Codex coding tasks (100% CREATE_NO_WINDOW)."""

from __future__ import annotations

import hashlib
import logging
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger("pilot.worktree")

_MAX_DIFF_BYTES = 64_000


def _run_git(repo: Path, args: list[str], *, timeout_s: float = 15.0) -> tuple[int, str, str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
            creationflags=flags,
        )
        return proc.returncode, (proc.stdout or ""), (proc.stderr or "")
    except FileNotFoundError:
        return 127, "", "git 未安装或不在 PATH 中"
    except subprocess.TimeoutExpired:
        return 124, "", f"git 命令超时 ({timeout_s}s)"
    except Exception as exc:
        return 1, "", str(exc)


def git_repo_info(workdir: Path) -> dict[str, Any]:
    """Inspect whether `workdir` is a valid Git repository with at least one commit."""
    if not workdir or not workdir.exists() or not workdir.is_dir():
        return {"is_git": False, "reason": "工作目录不存在"}
    rc, top_out, _ = _run_git(workdir, ["rev-parse", "--show-toplevel"], timeout_s=4.0)
    if rc != 0 or not top_out.strip():
        return {"is_git": False, "reason": "当前工作目录不是 Git 仓库"}
    repo_root = Path(top_out.strip())
    rc_h, head_out, _ = _run_git(repo_root, ["rev-parse", "--short", "HEAD"], timeout_s=4.0)
    if rc_h != 0 or not head_out.strip():
        return {"is_git": False, "repo_root": str(repo_root), "reason": "仓库尚无初始提交（无法创建 Worktree）"}
    _, br_out, _ = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout_s=4.0)
    _, st_out, _ = _run_git(repo_root, ["status", "--porcelain"], timeout_s=4.0)
    return {
        "is_git": True,
        "repo_root": str(repo_root),
        "branch": br_out.strip() or "HEAD",
        "head_short": head_out.strip(),
        "clean": not bool(st_out.strip()),
    }


def create_task_worktree(workdir: Path, data_dir: Path, task_id: int) -> dict[str, Any]:
    """Create an isolated git worktree under `<data_dir>/worktrees/` on branch `pilot/task-<id>-<hex>`."""
    info = git_repo_info(workdir)
    if not info.get("is_git"):
        raise ValueError(str(info.get("reason") or "当前目录不支持 Git Worktree 隔离"))
    repo_root = Path(info["repo_root"])
    repo_hash = hashlib.sha1(str(repo_root).lower().encode("utf-8")).hexdigest()[:8]
    token = secrets.token_hex(3)
    branch = f"pilot/task-{task_id}-{token}"
    wt_root = Path(data_dir) / "worktrees" / repo_hash
    wt_root.mkdir(parents=True, exist_ok=True)
    wt_path = wt_root / f"task-{task_id}-{token}"

    rc, out, err = _run_git(repo_root, ["worktree", "add", "-b", branch, str(wt_path), "HEAD"], timeout_s=25.0)
    if rc != 0:
        raise RuntimeError(f"创建 Git Worktree 失败：{(err or out).strip()[:240]}")

    # If workdir was a subdirectory inside repo_root, map the relative subpath inside the new worktree
    try:
        rel = workdir.resolve().relative_to(repo_root.resolve())
        effective_dir = wt_path / rel
    except Exception:
        effective_dir = wt_path

    return {
        "repo_root": str(repo_root),
        "worktree_path": str(wt_path),
        "effective_workdir": str(effective_dir),
        "branch": branch,
        "base_branch": info.get("branch") or "HEAD",
        "base_head": info.get("head_short") or "",
    }


def get_worktree_diff(wt_path: Path, *, base_branch: str = "HEAD") -> dict[str, Any]:
    """Inspect modified files, untracked files, and unified diff inside a task worktree."""
    if not wt_path or not wt_path.exists():
        return {"ok": False, "exists": False, "detail": "该任务的隔离工作树已清理或不存在"}

    _, st_out, _ = _run_git(wt_path, ["status", "--short"], timeout_s=8.0)
    changed_files = [line.strip() for line in st_out.splitlines() if line.strip()]

    # Compare against merge-base with base branch or current HEAD, plus working-tree diff
    _, stat_work, _ = _run_git(wt_path, ["diff", "--stat", "HEAD"], timeout_s=8.0)
    _, diff_work, _ = _run_git(wt_path, ["diff", "HEAD"], timeout_s=10.0)

    # Also capture any commits made by the agent directly inside the worktree branch
    _, log_out, _ = _run_git(wt_path, ["log", "-n", "5", "--oneline"], timeout_s=5.0)
    _, untracked_out, _ = _run_git(wt_path, ["ls-files", "--others", "--exclude-standard"], timeout_s=5.0)
    untracked = [u.strip() for u in untracked_out.splitlines() if u.strip()]

    diff_text = diff_work
    if untracked:
        preview_parts = [diff_text] if diff_text else []
        for uf in untracked[:8]:
            up = wt_path / uf
            try:
                if up.is_file() and up.stat().st_size <= 16_384:
                    txt = up.read_text(encoding="utf-8", errors="replace")
                    preview_parts.append(f"--- /dev/null\n+++ b/{uf}\n" + "\n".join("+" + l for l in txt.splitlines()[:120]))
                else:
                    preview_parts.append(f"+++ b/{uf} (新增文件)")
            except Exception:
                preview_parts.append(f"+++ b/{uf} (新增文件)")
        diff_text = "\n\n".join(p for p in preview_parts if p)

    truncated = False
    if len(diff_text) > _MAX_DIFF_BYTES:
        diff_text = diff_text[:_MAX_DIFF_BYTES] + "\n\n... (Diff 超过 64KB 已截断)"
        truncated = True

    return {
        "ok": True,
        "exists": True,
        "worktree_path": str(wt_path),
        "changed_files": changed_files,
        "untracked_files": untracked,
        "has_changes": bool(changed_files or diff_work.strip()),
        "diff_stat": stat_work.strip(),
        "diff_text": diff_text,
        "truncated": truncated,
        "recent_commits": [l.strip() for l in log_out.splitlines() if l.strip()],
    }


def merge_worktree_to_main(
    repo_dir: Path,
    wt_path: Path,
    branch: str,
    *,
    commit_msg: str = "chore(pilot): merge isolated task worktree",
) -> dict[str, Any]:
    """Safely commit worktree edits, merge into main repo (refusing dirty main repo), and clean up."""
    info = git_repo_info(repo_dir)
    if not info.get("is_git"):
        raise ValueError("主项目目录不是有效的 Git 仓库")
    repo_root = Path(info["repo_root"])
    if not wt_path.exists():
        raise FileNotFoundError("任务隔离工作树不存在或已被移除")

    # 1. Stage & commit uncommitted edits inside the isolated worktree first
    _, wt_status, _ = _run_git(wt_path, ["status", "--porcelain"], timeout_s=8.0)
    if wt_status.strip():
        rc_add, _, err_add = _run_git(wt_path, ["add", "-A"], timeout_s=10.0)
        if rc_add != 0:
            raise RuntimeError(f"暂存隔离区改动失败：{err_add.strip()}")
        rc_c, out_c, err_c = _run_git(
            wt_path,
            ["-c", "user.name=Freefall Pilot", "-c", "user.email=pilot@local", "commit", "-m", commit_msg],
            timeout_s=15.0,
        )
        if rc_c != 0:
            raise RuntimeError(f"提交隔离区改动失败：{(err_c or out_c).strip()[:240]}")

    # 2. Check main repo is clean so we NEVER clobber the user's in-progress manual edits!
    _, main_status, _ = _run_git(repo_root, ["status", "--porcelain"], timeout_s=8.0)
    if main_status.strip():
        raise RuntimeError(
            "主工作区存在未提交的本地修改，为防覆盖你的代码已暂停自动合并；"
            f"请先在主目录提交/暂存，或手动合并分支 `{branch}`。"
        )

    # 3. Merge branch into main repo
    rc_m, out_m, err_m = _run_git(repo_root, ["merge", "--no-edit", branch], timeout_s=20.0)
    if rc_m != 0:
        _run_git(repo_root, ["merge", "--abort"], timeout_s=8.0)
        raise RuntimeError(f"合并产生冲突，已自动回滚（保留分支 `{branch}` 供人工处理）：{(err_m or out_m).strip()[:240]}")

    # 4. Clean up worktree and branch
    _cleanup_worktree_and_branch(repo_root, wt_path, branch)
    return {
        "ok": True,
        "merged": True,
        "branch": branch,
        "target_branch": info.get("branch") or "HEAD",
        "detail": (out_m or "已合并到主分支并清理隔离目录").strip()[:300],
    }


def discard_worktree(repo_dir: Path, wt_path: Path, branch: str) -> dict[str, Any]:
    """Remove an isolated worktree and delete its temporary branch."""
    info = git_repo_info(repo_dir)
    repo_root = Path(info["repo_root"]) if info.get("is_git") else repo_dir
    _cleanup_worktree_and_branch(repo_root, wt_path, branch)
    return {
        "ok": True,
        "discarded": True,
        "branch": branch,
        "detail": f"已丢弃隔离分支 {branch} 并清理临时目录",
    }


def _cleanup_worktree_and_branch(repo_root: Path, wt_path: Path, branch: str) -> None:
    if wt_path.exists():
        rc, _, _ = _run_git(repo_root, ["worktree", "remove", "--force", str(wt_path)], timeout_s=15.0)
        if rc != 0 and wt_path.exists():
            shutil.rmtree(wt_path, ignore_errors=True)
    _run_git(repo_root, ["worktree", "prune"], timeout_s=8.0)
    if branch:
        _run_git(repo_root, ["branch", "-D", branch], timeout_s=8.0)
