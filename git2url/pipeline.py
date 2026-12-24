"""The pipeline: clone, detect, build, release. Failures keep the old version running."""

import json
import logging
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from prometheus_client import Counter, Histogram

from .build import build
from .config import Config
from .detect import UnknownStack, detect
from .kube import Kube
from .shell import CommandError
from .source import clone
from .store import Store

logger = logging.getLogger("git2url")

DEPLOYMENTS = Counter("git2url_deployments_total", "Finished deployments", ["cause", "result"])
STEP_SECONDS = Histogram(
    "git2url_step_seconds",
    "Time per pipeline step",
    ["step"],
    buckets=(1, 2, 5, 10, 20, 30, 60, 120, 300, 600),
)


class Pipeline:
    def __init__(self, store: Store, kube: Kube, config: Config):
        self.store = store
        self.kube = kube
        self.config = config
        self.wake = threading.Condition()
        self.stopping = False

    # --- workers ---

    def start(self) -> None:
        for number in range(self.config.workers):
            threading.Thread(target=self.work, name=f"worker-{number}", daemon=True).start()

    def stop(self) -> None:
        with self.wake:
            self.stopping = True
            self.wake.notify_all()

    def submit(self, app: str, cause: str, reuse: dict | None = None) -> int:
        deployment_id = self.store.enqueue(app, cause, reuse)
        with self.wake:
            self.wake.notify_all()
        return deployment_id

    def work(self) -> None:
        while not self.stopping:
            job = self.store.claim()
            if job:
                self.process(job)
                with self.wake:
                    self.wake.notify_all()  # the same app may have another job waiting
            else:
                with self.wake:
                    self.wake.wait(timeout=1)

    # --- one deployment ---

    def process(self, job: dict) -> None:
        try:
            self.deploy(job)
        except (CommandError, UnknownStack) as error:
            self.store.fail(job["id"], str(error))
        except Exception:
            # A bug here must not kill the worker and block every other app.
            logger.exception("deployment %s crashed", job["id"])
            self.store.fail(job["id"], "Internal error in git2url. See the server log.")
        else:
            self.store.go_live(job)
        result = self.store.deployment(job["id"])["status"]
        DEPLOYMENTS.labels(job["cause"], result).inc()

    def deploy(self, job: dict) -> None:
        app = self.store.app(job["app"])
        steps: dict[str, float] = {}

        @contextmanager
        def step(name: str):
            start = time.monotonic()
            try:
                yield lambda line: self.store.log(job["id"], name, line)
            finally:
                seconds = time.monotonic() - start
                steps[name] = round(seconds, 1)
                self.store.update(job["id"], steps=json.dumps(steps))
                STEP_SECONDS.labels(name).observe(seconds)

        image, sha = job["image"], job["commit_sha"]
        if image is None:
            with tempfile.TemporaryDirectory(prefix="git2url-") as scratch:
                repo = Path(scratch) / "repo"
                with step("clone") as log:
                    sha = clone(app["repo_url"], app["branch"], repo, self.config, log)
                    log(f"commit {sha}")
                    self.store.update(job["id"], commit_sha=sha)
                with step("detect") as log:
                    plan = detect(repo)
                    log(f"stack: {plan.stack}")
                    for line in (plan.dockerfile or "").splitlines():
                        log(f"  {line}")
                with step("build") as log:
                    image = build(app["name"], sha, repo, plan, self.config, log)
                    self.store.update(job["id"], image=image)

        with step("release") as log:
            log(f"image {image}")
            try:
                self.kube.deploy(app["name"], image, sha, job["id"], log)
            except CommandError:
                self.put_back(app, log)
                raise

    def put_back(self, app: dict, log) -> None:
        """Return the cluster to the last good version after a failed release."""
        live = app["live_id"] and self.store.deployment(app["live_id"])
        try:
            if live:
                log(f"putting back deployment {live['id']}")
                self.kube.deploy(app["name"], live["image"], live["commit_sha"], live["id"], log)
            else:
                log("first deployment, so there is nothing to put back")
                self.kube.remove_workload(app["name"])
        except CommandError as error:
            log(f"could not clean up: {error}")
