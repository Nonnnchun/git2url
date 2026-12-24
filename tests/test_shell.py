import time

import pytest

from git2url.shell import CommandError, run


def test_output_is_streamed_and_returned():
    seen = []
    assert run(["printf", "a\\nb\\n"], seen.append) == "a\nb\n"
    assert seen == ["a", "b"]


def test_failure_carries_the_last_line():
    with pytest.raises(CommandError, match="sh failed: boom"):
        run(["sh", "-c", "echo start; echo boom >&2; exit 3"])


def test_timeout_also_kills_children():
    start = time.monotonic()
    with pytest.raises(CommandError, match="longer than 1s"):
        run(["sh", "-c", "sleep 30 & wait"], timeout=1)
    assert time.monotonic() - start < 5


def test_children_never_see_the_token(monkeypatch):
    monkeypatch.setenv("GIT2URL_TOKEN", "secret")
    assert "secret" not in run(["env"])
