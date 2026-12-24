"""HTTP API, GitHub webhook and the web page."""

import hashlib
import hmac
import json
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from .config import Config
from .kube import Kube
from .pipeline import Pipeline
from .shell import CommandError
from .source import check_branch, check_repo_url
from .store import Store

PAGE = Path(__file__).parent / "static" / "index.html"
NAME = r"^[a-z][a-z0-9-]{0,38}[a-z0-9]$"
ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
MAX_WEBHOOK_BYTES = 5_000_000


class NewApp(BaseModel):
    name: str = Field(pattern=NAME)
    repo_url: str = Field(max_length=300)
    branch: str | None = None


class Rollback(BaseModel):
    deployment_id: int


def create_app(config: Config, store: Store, kube: Kube, pipeline: Pipeline) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.recover()
        pipeline.start()
        yield
        pipeline.stop()

    api = FastAPI(title="git2url", lifespan=lifespan)

    def check_token(authorization: Annotated[str, Header()] = "") -> None:
        if not hmac.compare_digest(authorization.encode(), f"Bearer {config.token}".encode()):
            raise HTTPException(401, "Missing or wrong token")

    def find_app(name: str) -> dict:
        app = store.app(name)
        if app is None:
            raise HTTPException(404, "No such app")
        return app

    auth = [Depends(check_token)]
    AppRow = Annotated[dict, Depends(find_app)]

    def public(app: dict) -> dict:
        latest = store.deployments(app["name"], limit=1)
        return {
            "name": app["name"],
            "repo_url": app["repo_url"],
            "branch": app["branch"],
            "url": f"http://{app['name']}.{config.app_domain}",
            "live_id": app["live_id"],
            "latest": latest[0] if latest else None,
        }

    # --- apps ---

    @api.post("/api/apps", status_code=201, dependencies=auth)
    def create(new: NewApp) -> dict:
        try:
            repo_url = check_repo_url(new.repo_url, config.git_hosts)
            branch = check_branch(new.branch) if new.branch else None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        secret = secrets.token_hex(32)
        if not store.add_app(new.name, repo_url, branch, secret):
            raise HTTPException(409, "That name is taken")
        deployment_id = pipeline.submit(new.name, "create")
        # The only time the webhook secret is shown.
        return {
            **public(store.app(new.name)),
            "deployment_id": deployment_id,
            "webhook_path": f"/hooks/github/{new.name}",
            "webhook_secret": secret,
        }

    @api.get("/api/apps", dependencies=auth)
    def list_apps() -> list[dict]:
        return [public(app) for app in store.apps()]

    @api.get("/api/apps/{name}", dependencies=auth)
    def show(app: AppRow) -> dict:
        return {**public(app), "deployments": store.deployments(app["name"])}

    @api.delete("/api/apps/{name}", status_code=204, dependencies=auth)
    def delete(app: AppRow) -> None:
        if not store.delete_app(app["name"]):
            raise HTTPException(409, "A deployment is running. Try again when it is done.")
        kube.delete_app(app["name"])

    # --- deployments ---

    @api.post("/api/apps/{name}/deploy", status_code=202, dependencies=auth)
    def deploy(app: AppRow) -> dict:
        return {"deployment_id": pipeline.submit(app["name"], "manual")}

    @api.post("/api/apps/{name}/rollback", status_code=202, dependencies=auth)
    def rollback(app: AppRow, body: Rollback) -> dict:
        old = store.deployment(body.deployment_id)
        if old is None or old["app"] != app["name"] or old["status"] != "replaced":
            raise HTTPException(422, "Choose an earlier deployment of this app that worked")
        return {"deployment_id": pipeline.submit(app["name"], "rollback", reuse=old)}

    @api.get("/api/deployments/{deployment_id}", dependencies=auth)
    def deployment(deployment_id: int, after: int = 0) -> dict:
        found = store.deployment(deployment_id)
        if found is None:
            raise HTTPException(404, "No such deployment")
        return {**found, "logs": store.logs(deployment_id, after)}

    # --- settings ---

    @api.get("/api/apps/{name}/env", dependencies=auth)
    def env_keys(app: AppRow) -> list[str]:
        return kube.env_keys(app["name"])

    @api.put("/api/apps/{name}/env", status_code=202, dependencies=auth)
    def set_env(app: AppRow, values: dict[str, str]) -> dict:
        for key in values:
            if not ENV_KEY.fullmatch(key) or key in ("PORT", "HOME"):
                raise HTTPException(422, f"{key!r} can't be used as a setting name")
        kube.set_env(app["name"], values)
        live = app["live_id"] and store.deployment(app["live_id"])
        # Before the first success there is nothing to restart.
        return {
            "deployment_id": pipeline.submit(app["name"], "settings", reuse=live) if live else None
        }

    # --- GitHub ---

    @api.post("/hooks/github/{name}", status_code=202)
    async def github(
        name: str,
        request: Request,
        x_github_event: Annotated[str, Header()] = "",
        x_hub_signature_256: Annotated[str, Header()] = "",
    ) -> dict:
        if int(request.headers.get("content-length", 0)) > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "Too large")
        body = await request.body()
        app = store.app(name)
        # An unknown app gets the same answer as a bad signature, so this
        # endpoint can't be used to find out which apps exist.
        key = app["webhook_secret"] if app else secrets.token_hex(32)
        expected = "sha256=" + hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), x_hub_signature_256.encode()):
            raise HTTPException(401, "Bad signature")
        if x_github_event != "push":
            return {"ignored": f"event {x_github_event}"}

        try:
            push = json.loads(body)
            ref, default = push["ref"], push["repository"]["default_branch"]
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, "Not a push event") from None
        if ref != f"refs/heads/{app['branch'] or default}" or push.get("deleted"):
            return {"ignored": f"push to {ref}"}
        return {"deployment_id": pipeline.submit(name, "push")}

    # --- pages for people and machines ---

    @api.exception_handler(CommandError)
    async def cluster_problem(_: Request, error: CommandError) -> Response:
        return Response(json.dumps({"detail": str(error)}), 502, media_type="application/json")

    @api.get("/", include_in_schema=False)
    def page() -> FileResponse:
        policy = "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
        return FileResponse(PAGE, headers={"Content-Security-Policy": policy})

    @api.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @api.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return api
