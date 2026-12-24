"""Get the code: check the link, clone it, remember the exact commit."""

import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from .config import Config
from .shell import CommandError, Log, run

PATH_RE = re.compile(r"/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+")
BRANCH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}")


def check_repo_url(url: str, hosts: tuple[str, ...]) -> str:
    """Return a clean https URL, or raise ValueError.

    Only known hosts are allowed. Otherwise a link like https://10.0.0.1/x
    would make this server probe its own network.
    """
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or parts.netloc.lower() not in hosts:
        raise ValueError(f"Use an https link to {' or '.join(hosts)}")
    path = parts.path.rstrip("/").removesuffix(".git")
    if not PATH_RE.fullmatch(path) or ".." in path or parts.query or parts.fragment:
        raise ValueError("That is not a link to a repository")
    return f"https://{parts.netloc.lower()}{path}"


def check_branch(branch: str) -> str:
    """Raise ValueError for names git could mistake for an option or a range."""
    if not BRANCH_RE.fullmatch(branch) or ".." in branch:
        raise ValueError("That is not a valid branch name")
    return branch


def clone(repo_url: str, branch: str | None, target: Path, config: Config, log: Log) -> str:
    """Clone the newest commit into target and return its SHA."""
    command = ["git", "clone", "--depth=1", "--single-branch", "--no-tags"]
    if branch:
        command.append(f"--branch={branch}")
    command += ["--", repo_url, str(target)]
    env = {
        "GIT_TERMINAL_PROMPT": "0",  # private repo: fail, don't wait for a password
        "GIT_ALLOW_PROTOCOL": config.git_protocols,
        "GIT_LFS_SKIP_SMUDGE": "1",
    }
    run(command, log, timeout=120, env=env)
    sha = run(["git", "-C", str(target), "rev-parse", "HEAD"]).strip()

    # The history must not end up inside the image, where a static site would serve it.
    shutil.rmtree(target / ".git")

    size_mb = sum(f.lstat().st_size for f in target.rglob("*")) / 1_000_000
    if size_mb > config.max_repo_mb:
        raise CommandError(f"The repository is {size_mb:.0f} MB, the limit is {config.max_repo_mb}")
    return sha
