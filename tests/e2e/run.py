"""End-to-end test: the real server, real git, real Docker and a real cluster.

Needs scripts/up.sh first. Repositories are local folders: a git config rule
rewrites https://github.com/e2e/* to them, so the normal code path is used.
"""

import hashlib
import hmac
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "e2e-token-e2e-token"
API = ("127.0.0.1", 8000)
INGRESS = ("127.0.0.1", int(os.environ.get("E2E_INGRESS_PORT", "8081")))


def request(server, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection(*server, timeout=15)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.read().decode()
    finally:
        connection.close()


def api(method, path, body=None, want=(200, 201, 202, 204)):
    status, text = request(
        API,
        method,
        "/api" + path,
        json.dumps(body) if body is not None else None,
        {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    assert status in want, f"{method} {path} gave {status}: {text}"
    return json.loads(text) if text else None


def visit(app, path="/"):
    return request(INGRESS, "GET", path, headers={"Host": f"{app}.localhost"})


def finish(deployment_id):
    for _ in range(600):
        found = api("GET", f"/deployments/{deployment_id}")
        if found["status"] not in ("queued", "running"):
            return found
        time.sleep(0.5)
    raise AssertionError(f"deployment {deployment_id} never finished")


def expect_live(deployment_id):
    found = finish(deployment_id)
    log = "\n".join(line["line"] for line in found["logs"])
    assert found["status"] == "live", f"{found['error']}\n{log}"
    return found


def eventually(check, what, seconds=20):
    deadline = time.monotonic() + seconds
    while not (result := check()):
        assert time.monotonic() < deadline, f"gave up waiting for {what}"
        time.sleep(0.3)
    return result


class Repo:
    def __init__(self, root: Path, name: str):
        self.path = root / name
        shutil.copytree(FIXTURES / name, self.path)
        self.git("init", "-q", "-b", "main")
        self.commit("first")

    def git(self, *args):
        identity = ["-c", "user.name=e2e", "-c", "user.email=e2e@example.com"]
        subprocess.run(["git", "-C", self.path, *identity, *args], check=True)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def change(self, old, new):
        main = self.path / "main.py"
        main.write_text(main.read_text().replace(old, new))
        self.commit(new)


class Visitors:
    """Requests the app non-stop and remembers every answer that wasn't a 200."""

    def __init__(self, app):
        self.app, self.total, self.errors = app, 0, []
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.loop)

    def loop(self):
        while not self.done.is_set():
            try:
                status, _ = visit(self.app)
            except OSError as error:
                status = repr(error)
            self.total += 1
            if status != 200:
                self.errors.append(status)
            time.sleep(0.02)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()


def push(app, secret):
    body = json.dumps({"ref": "refs/heads/main", "repository": {"default_branch": "main"}})
    signature = "sha256=" + hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    headers = {"X-GitHub-Event": "push", "X-Hub-Signature-256": signature}
    return request(API, "POST", f"/hooks/github/{app}", body, headers)


def scenarios(repos: dict[str, Repo]):
    apps = {
        name: api(
            "POST", "/apps", {"name": f"e2e-{name}", "repo_url": f"https://github.com/e2e/{name}"}
        )
        for name in repos
    }
    done = {name: expect_live(app["deployment_id"]) for name, app in apps.items()}
    py, first = "e2e-python", apps["python"]["deployment_id"]

    eventually(lambda: visit("e2e-static") == (200, "<h1>static site</h1>\n"), "static site")
    eventually(lambda: visit("e2e-node") == (200, "hello from node"), "node app")
    eventually(lambda: visit(py) == (200, "v1 greeting=none"), "python app")
    for name, found in done.items():
        yield f"{name} repo is running, steps in seconds: {found['steps']}"

    assert visit("e2e-static", "/.git/HEAD")[0] == 404
    yield "git history is not published"

    answer = visit(py, "/probe?host=web.app-e2e-static.svc.cluster.local")[1]
    assert answer == "blocked", answer
    yield "one app cannot reach another app"

    assert push(py, "wrong secret")[0] == 401
    repos["python"].change('"v1"', '"v2"')
    secret = apps["python"]["webhook_secret"]
    with Visitors(py) as visitors:
        status, text = push(py, secret)
        assert status == 202, text
        second = expect_live(json.loads(text)["deployment_id"])
        eventually(lambda: visit(py)[1].startswith("v2"), "v2")
        time.sleep(7)  # include the old pod shutting down
    assert not visitors.errors, f"{len(visitors.errors)} errors: {visitors.errors[:5]}"
    yield f"signed push released v2 with 0 of {visitors.total} requests failed"

    repos["python"].change('VERSION = "v2"', 'raise SystemExit("no database")')
    with Visitors(py) as visitors:
        broken = finish(json.loads(push(py, secret)[1])["deployment_id"])
    assert broken["status"] == "failed", broken
    assert any("no database" in line["line"] for line in broken["logs"]), "app output missing"
    assert not visitors.errors, f"{len(visitors.errors)} errors: {visitors.errors[:5]}"
    assert visit(py)[1].startswith("v2")
    yield f"broken push was rejected, v2 stayed up, 0 of {visitors.total} requests failed"

    start = time.monotonic()
    back = api("POST", f"/apps/{py}/rollback", {"deployment_id": first})["deployment_id"]
    back = expect_live(back)
    eventually(lambda: visit(py)[1].startswith("v1"), "v1")
    seconds = time.monotonic() - start
    assert list(back["steps"]) == ["release"] and back["image"] == done["python"]["image"]
    assert second["image"] != back["image"]
    yield f"rollback to v1 took {seconds:.1f}s without a rebuild"

    settings = api("PUT", f"/apps/{py}/env", {"GREETING": "sawasdee"})
    expect_live(settings["deployment_id"])
    eventually(lambda: visit(py)[1] == "v1 greeting=sawasdee", "new setting")
    assert api("GET", f"/apps/{py}/env") == ["GREETING"]
    yield "settings reach the app, and the API only lists their names"

    for app in apps.values():
        api("DELETE", f"/apps/{app['name']}")
    eventually(lambda: visit(py)[0] == 404, "the app to disappear")
    assert api("GET", "/apps") == []
    again = {"name": py, "repo_url": "https://github.com/e2e/static"}
    expect_live(api("POST", "/apps", again)["deployment_id"])
    eventually(lambda: "static" in visit(py)[1], "the reused name")
    api("DELETE", f"/apps/{py}")
    yield "deleted apps are gone, and the name can be used again at once"


def main():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        repos = {name: Repo(root / "repos", name) for name in ("static", "python", "node")}
        home = root / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(
            f'[url "file://{root}/repos/"]\n\tinsteadOf = https://github.com/e2e/\n'
            "[safe]\n\tdirectory = *\n"
        )
        env = os.environ | {
            "KUBECONFIG": os.environ.get("KUBECONFIG", str(Path.home() / ".kube/config")),
            "HOME": str(home),
            "GIT2URL_TOKEN": TOKEN,
            "GIT2URL_DATA_DIR": str(root / "data"),
            "GIT2URL_GIT_PROTOCOLS": "https:file",
        }
        server = subprocess.Popen([sys.executable, "-m", "git2url"], env=env)
        try:
            eventually(lambda: server.poll() is None and up(), "git2url to start")
            for line in scenarios(repos):
                print(f"PASS  {line}", flush=True)
        finally:
            server.terminate()
            server.wait()
    print("all scenarios passed")


def up():
    try:
        return request(API, "GET", "/healthz")[0] == 200
    except OSError:
        return False


if __name__ == "__main__":
    main()
