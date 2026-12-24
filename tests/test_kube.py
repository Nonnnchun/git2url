import json

import pytest

from git2url import kube as module
from git2url.config import Config
from git2url.kube import Kube, isolation, workload


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(
        module, "run", lambda command, log=None, **kw: seen.append((command, kw)) or ""
    )
    return seen


def test_every_call_names_the_cluster(calls):
    Kube(Config(token="", kube_context="kind-x")).delete_app("web")
    assert calls[0][0][:2] == ["kubectl", "--context=kind-x"]


def test_secret_values_go_through_stdin_not_arguments(calls):
    Kube(Config(token="")).set_env("web", {"KEY": "hunter2"})
    command, options = calls[0]
    assert "hunter2" not in " ".join(command)
    secret = json.loads(options["stdin"])["items"][-1]
    assert secret["data"] == {"KEY": "aHVudGVyMg=="}


def test_apps_cannot_reach_private_networks():
    policy = next(o for o in isolation("web") if o["kind"] == "NetworkPolicy")
    internet = policy["spec"]["egress"][1]["to"][0]["ipBlock"]
    assert {"10.0.0.0/8", "169.254.0.0/16"} <= set(internet["except"])


def test_deployment_can_be_traced_to_its_commit():
    web = workload("web", "img@sha256:x", "abcdef1234567890", 7, "web.localhost")[0]
    labels = web["spec"]["template"]["metadata"]["labels"]
    assert labels["git2url/commit"] == "abcdef123456"
    assert labels["git2url/deployment"] == "7"


def test_reusing_a_name_waits_for_the_old_app_to_go(monkeypatch):
    seen = []

    def fake(command, log=None, **kw):
        seen.append(command[2])
        return "Terminating" if command[2] == "get" else ""

    monkeypatch.setattr(module, "run", fake)
    Kube(Config(token="")).deploy("web", "img", "c" * 40, 1, lambda line: None)
    assert seen == ["get", "wait", "apply", "apply", "rollout"]
