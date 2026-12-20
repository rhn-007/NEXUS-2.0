"""Read-only Git branch and update status for the start-up screen (no Qt).

Only reads. It never fetches, pulls, checks out or changes anything, so the
"behind/ahead" numbers are relative to the last time Git itself fetched.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

GIT_TIMEOUT = 4.0


@dataclass
class GitReport:
    available: bool = False      # a Git checkout was found
    branch: str = ""
    commit: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    dirty: int = 0               # files with uncommitted changes
    error: str = ""

    def summary(self):
        if not self.available:
            return self.error or "not a Git checkout"

        parts = [self.branch or "detached HEAD"]
        if self.commit:
            parts.append(self.commit)

        if self.upstream:
            if self.ahead or self.behind:
                bits = []
                if self.behind:
                    bits.append(f"{self.behind} behind")
                if self.ahead:
                    bits.append(f"{self.ahead} ahead")
                parts.append(f"{', '.join(bits)} of {self.upstream} (as of last fetch)")
            else:
                parts.append(f"up to date with {self.upstream} (as of last fetch)")
        else:
            parts.append("no upstream branch")

        if self.dirty:
            parts.append(f"{self.dirty} changed file{'s' if self.dirty != 1 else ''}")

        return "  |  ".join(parts)


def _git(args, cwd, timeout=GIT_TIMEOUT):
    result = subprocess.run(
        ["git"] + list(args),
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "git failed").strip())
    return result.stdout.strip()


def read_git_status(repo_dir=None, runner=_git):
    """Describe the checkout in `repo_dir`. Never raises."""

    repo = Path(repo_dir) if repo_dir else Path(__file__).resolve().parent.parent
    report = GitReport()

    try:
        runner(["rev-parse", "--is-inside-work-tree"], repo)
    except FileNotFoundError:
        report.error = "Git is not installed"
        return report
    except subprocess.TimeoutExpired:
        report.error = "Git did not answer in time"
        return report
    except Exception as error:
        report.error = "not a Git checkout"
        return report

    report.available = True

    try:
        report.branch = runner(["rev-parse", "--abbrev-ref", "HEAD"], repo)
        if report.branch == "HEAD":
            report.branch = ""
        report.commit = runner(["rev-parse", "--short", "HEAD"], repo)
    except Exception as error:
        report.error = str(error)
        return report

    try:
        report.upstream = runner(
            ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], repo)
        counts = runner(["rev-list", "--left-right", "--count", "HEAD...@{u}"], repo).split()
        if len(counts) == 2:
            report.ahead, report.behind = int(counts[0]), int(counts[1])
    except Exception:
        report.upstream = ""

    try:
        changed = runner(["status", "--porcelain"], repo)
        report.dirty = len([line for line in changed.splitlines() if line.strip()])
    except Exception:
        pass

    return report
