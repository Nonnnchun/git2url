import pytest

from git2url.store import Store


@pytest.fixture
def two_apps(store):
    store.add_app("a", "https://github.com/x/a", None, "s")
    store.add_app("b", "https://github.com/x/b", None, "s")
    return store


def test_name_can_be_used_once(two_apps):
    assert two_apps.add_app("a", "https://github.com/x/other", None, "s") is False


def test_newest_job_wins_and_older_ones_are_skipped(two_apps):
    first, second = two_apps.enqueue("a", "push"), two_apps.enqueue("a", "push")
    assert two_apps.claim()["id"] == second
    assert two_apps.deployment(first)["status"] == "skipped"
    assert two_apps.claim() is None


def test_one_app_never_runs_twice_but_other_apps_continue(two_apps):
    first = two_apps.enqueue("a", "push")
    assert two_apps.claim()["id"] == first
    waiting, other = two_apps.enqueue("a", "push"), two_apps.enqueue("b", "push")
    assert two_apps.claim()["id"] == other
    assert two_apps.claim() is None
    two_apps.go_live({"id": first, "app": "a"})
    assert two_apps.claim()["id"] == waiting


def test_only_one_deployment_is_live(two_apps):
    first, second = two_apps.enqueue("a", "push"), None
    two_apps.go_live(two_apps.claim())
    second = two_apps.enqueue("a", "push")
    two_apps.go_live(two_apps.claim())
    assert two_apps.deployment(first)["status"] == "replaced"
    assert two_apps.app("a")["live_id"] == second


def test_restart_fails_the_running_job_and_keeps_the_queue(tmp_path):
    store = Store(tmp_path / "db")
    store.add_app("a", "https://github.com/x/a", None, "s")
    running = store.enqueue("a", "push")
    store.claim()
    waiting = store.enqueue("a", "push")

    reopened = Store(tmp_path / "db")
    assert reopened.recover() == 1
    assert reopened.deployment(running)["status"] == "failed"
    assert reopened.claim()["id"] == waiting


def test_app_with_a_running_deployment_cannot_be_deleted(two_apps):
    two_apps.enqueue("a", "push")
    two_apps.claim()
    assert two_apps.delete_app("a") is False
    assert two_apps.delete_app("b") is True


def test_logs_continue_after_an_id(two_apps):
    job = two_apps.enqueue("a", "push")
    for line in ("one", "two"):
        two_apps.log(job, "build", line)
    first = two_apps.logs(job)[0]
    assert [entry["line"] for entry in two_apps.logs(job, after=first["id"])] == ["two"]
