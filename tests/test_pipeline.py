import pytest

from git2url import pipeline as module
from git2url.detect import Plan
from git2url.pipeline import Pipeline
from git2url.shell import CommandError


@pytest.fixture
def pipeline(store, kube, config, monkeypatch):
    """The real pipeline with git and docker replaced. Images are named img-1, img-2, ..."""
    built = iter(range(1, 100))
    monkeypatch.setattr(module, "clone", lambda *args: "c" * 40)
    monkeypatch.setattr(module, "detect", lambda repo: Plan("static", "FROM x"))
    monkeypatch.setattr(module, "build", lambda *args: f"img-{next(built)}")
    store.add_app("web", "https://github.com/x/web", None, "s")
    return Pipeline(store, kube, config)


def run(pipeline, cause="push", reuse=None):
    deployment_id = pipeline.submit("web", cause, reuse)
    pipeline.process(pipeline.store.claim())
    return pipeline.store.deployment(deployment_id)


def test_success_goes_live_and_records_every_step(pipeline):
    done = run(pipeline)
    assert done["status"] == "live"
    assert done["image"] == "img-1"
    assert list(done["steps"]) == ["clone", "detect", "build", "release"]


def test_failed_release_puts_the_live_version_back(pipeline, kube):
    good = run(pipeline)
    kube.broken.add("img-2")
    bad = run(pipeline)
    assert bad["status"] == "failed"
    assert kube.deployed[-1] == ("web", "img-1", good["id"])
    assert pipeline.store.app("web")["live_id"] == good["id"]


def test_failed_first_release_leaves_nothing_running(pipeline, kube):
    kube.broken.add("img-1")
    assert run(pipeline)["status"] == "failed"
    assert kube.removed == ["web"]


def test_failed_build_never_touches_the_cluster(pipeline, kube, monkeypatch):
    def fail(*args):
        raise CommandError("docker failed: no space left")

    monkeypatch.setattr(module, "build", fail)
    done = run(pipeline)
    assert (done["status"], done["error"]) == ("failed", "docker failed: no space left")
    assert kube.deployed == []


def test_rollback_reuses_the_image_without_building(pipeline, kube):
    first = run(pipeline)
    run(pipeline)
    back = run(pipeline, "rollback", reuse=first)
    assert back["status"] == "live"
    assert back["image"] == first["image"]
    assert list(back["steps"]) == ["release"]


def test_unexpected_bug_fails_the_job_but_hides_details(pipeline, monkeypatch):
    monkeypatch.setattr(module, "detect", lambda repo: 1 / 0)
    done = run(pipeline)
    assert done["status"] == "failed"
    assert "division" not in done["error"]
