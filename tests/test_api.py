import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from git2url.api import create_app
from git2url.pipeline import Pipeline

from .conftest import TOKEN

NEW = {"name": "web", "repo_url": "https://github.com/x/web"}


@pytest.fixture
def client(config, store, kube):
    # No "with": the workers don't start, so jobs stay queued and tests stay predictable.
    api = create_app(config, store, kube, Pipeline(store, kube, config))
    return TestClient(api, headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def web(client):
    return client.post("/api/apps", json=NEW).json()


def go_live(store, app="web", image="img"):
    job = store.claim() or (store.enqueue(app, "push") and store.claim())
    store.update(job["id"], image=image, commit_sha="c" * 40)
    store.go_live(job)
    return job["id"]


@pytest.mark.parametrize("header", ["", "Bearer wrong", TOKEN, "Bearer ä"])
def test_every_api_route_needs_the_token(client, header):
    routes = [
        (method.upper(), path)
        for path, methods in client.app.openapi()["paths"].items()
        if path.startswith("/api/")
        for method in methods
    ]
    assert len(routes) >= 9
    for method, path in routes:
        path = path.replace("{name}", "web").replace("{deployment_id}", "1")
        answer = client.request(method, path, headers={"Authorization": header.encode()})
        assert answer.status_code == 401, (method, path)


def test_create_queues_a_deployment_and_shows_the_secret_once(client, web):
    assert web["url"] == "http://web.localhost:8081"
    assert web["latest"]["status"] == "queued"
    assert len(web["webhook_secret"]) == 64
    assert web["webhook_secret"] not in client.get("/api/apps/web").text


@pytest.mark.parametrize("name", ["", "A", "-a", "a-", "a.b", "a/b", "a" * 41])
def test_bad_names_are_refused(client, name):
    assert client.post("/api/apps", json=NEW | {"name": name}).status_code == 422


def test_bad_links_and_taken_names_are_refused(client, web):
    bad = {"name": "two", "repo_url": "https://10.0.0.1/x/y"}
    assert client.post("/api/apps", json=bad).status_code == 422
    assert client.post("/api/apps", json=NEW).status_code == 409


def send(client, secret, body, event="push", app="web"):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    headers = {"X-GitHub-Event": event, "X-Hub-Signature-256": signature}
    return client.post(f"/hooks/github/{app}", content=raw, headers=headers)


PUSH = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}


def test_signed_push_deploys(client, web, store):
    answer = send(client, web["webhook_secret"], PUSH)
    assert store.deployment(answer.json()["deployment_id"])["cause"] == "push"


def test_wrong_signature_and_unknown_app_look_the_same(client, web):
    wrong, unknown = send(client, "guess", PUSH), send(client, "guess", PUSH, app="ghost")
    assert (wrong.status_code, wrong.text) == (unknown.status_code, unknown.text)
    assert wrong.status_code == 401


@pytest.mark.parametrize(
    ("body", "event"),
    [
        (PUSH | {"ref": "refs/heads/feature"}, "push"),
        (PUSH | {"ref": "refs/tags/v1"}, "push"),
        (PUSH | {"deleted": True}, "push"),
        ({"zen": "hi"}, "ping"),
    ],
)
def test_other_events_are_ignored(client, web, store, body, event):
    assert "ignored" in send(client, web["webhook_secret"], body, event).json()
    assert len(store.deployments("web")) == 1


@pytest.mark.parametrize("body", [b"not json", b"[]", b"{}"])
def test_signed_garbage_is_a_400(client, web, body):
    assert send(client, web["webhook_secret"], body).status_code == 400


def test_rollback_only_to_a_version_that_worked(client, web, store):
    first = go_live(store)
    second = go_live(store, image="img-2")
    client.post("/api/apps", json=NEW | {"name": "other"})

    def rollback(app, target):
        return client.post(f"/api/apps/{app}/rollback", json={"deployment_id": target})

    assert rollback("web", second).status_code == 422  # already live
    assert rollback("web", 999).status_code == 422
    assert rollback("other", first).status_code == 422  # someone else's image
    queued = store.deployment(rollback("web", first).json()["deployment_id"])
    assert (queued["cause"], queued["image"]) == ("rollback", "img")


def test_settings_show_names_but_never_values(client, web, store):
    go_live(store)
    answer = client.put("/api/apps/web/env", json={"DB_PASSWORD": "hunter2"})
    assert store.deployment(answer.json()["deployment_id"])["cause"] == "settings"
    listed = client.get("/api/apps/web/env")
    assert listed.json() == ["DB_PASSWORD"]
    assert "hunter2" not in listed.text


@pytest.mark.parametrize("key", ["PORT", "HOME", "A-B", "1A", "A=B", ""])
def test_bad_setting_names_are_refused(client, web, key):
    assert client.put("/api/apps/web/env", json={key: "x"}).status_code == 422


def test_delete_waits_for_a_running_deployment(client, web, store, kube):
    store.claim()
    assert client.delete("/api/apps/web").status_code == 409
    assert kube.deleted == []
    store.fail(web["deployment_id"], "x")
    assert client.delete("/api/apps/web").status_code == 204
    assert kube.deleted == ["web"]


def test_page_and_probes_need_no_token(client):
    for path in ("/", "/healthz", "/metrics"):
        assert client.get(path, headers={"Authorization": ""}).status_code == 200
