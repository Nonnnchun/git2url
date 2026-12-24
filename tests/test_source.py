import subprocess

import pytest

from git2url.config import Config
from git2url.shell import CommandError
from git2url.source import check_branch, check_repo_url, clone

HOSTS = ("github.com", "gitlab.com")


@pytest.mark.parametrize(
    ("given", "clean"),
    [
        ("https://github.com/me/app", "https://github.com/me/app"),
        (" https://GitHub.com/me/app.git/ ", "https://github.com/me/app"),
        ("https://gitlab.com/group/sub/app", "https://gitlab.com/group/sub/app"),
    ],
)
def test_good_links_are_cleaned(given, clean):
    assert check_repo_url(given, HOSTS) == clean


@pytest.mark.parametrize(
    "bad",
    [
        "http://github.com/me/app",
        "file:///etc",
        "ssh://git@github.com/me/app",
        "https://10.0.0.1/me/app",
        "https://github.com.evil.com/me/app",
        "https://user:pass@github.com/me/app",
        "https://github.com:22/me/app",
        "https://github.com/me",
        "https://github.com/me/../app",
        "https://github.com/me/app?x=1",
        "https://github.com/me/app;id",
        "--upload-pack=id",
        "",
    ],
)
def test_bad_links_are_refused(bad):
    with pytest.raises(ValueError):
        check_repo_url(bad, HOSTS)


@pytest.mark.parametrize("bad", ["--upload-pack=id", "a..b", "a b", "", "$(id)"])
def test_bad_branches_are_refused(bad):
    with pytest.raises(ValueError):
        check_branch(bad)


@pytest.fixture
def origin(tmp_path):
    path = tmp_path / "origin"
    path.mkdir()
    (path / "index.html").write_text("hi")
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for command in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "one"]):
        subprocess.run([*git, *command], check=True)
    return path


def test_clone_returns_the_commit_and_drops_history(origin, tmp_path):
    config = Config(token="", git_protocols="file")
    sha = clone(f"file://{origin}", "main", tmp_path / "copy", config, lambda line: None)
    assert len(sha) == 40
    assert [f.name for f in (tmp_path / "copy").iterdir()] == ["index.html"]


def test_only_https_is_allowed_by_default(origin, tmp_path):
    with pytest.raises(CommandError):
        clone(f"file://{origin}", None, tmp_path / "copy", Config(token=""), lambda line: None)


def test_huge_repo_is_refused(origin, tmp_path):
    config = Config(token="", git_protocols="file", max_repo_mb=0)
    with pytest.raises(CommandError, match="limit"):
        clone(f"file://{origin}", None, tmp_path / "copy", config, lambda line: None)
