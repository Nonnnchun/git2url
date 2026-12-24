"""Settings, read once from GIT2URL_* environment variables."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    token: str
    data_dir: Path = Path("data")
    registry: str = "localhost:5001"
    # Always passed to kubectl, so a different current context is never touched.
    kube_context: str = "kind-git2url"
    app_domain: str = "localhost:8081"
    git_hosts: tuple[str, ...] = ("github.com", "gitlab.com")
    git_protocols: str = "https"
    max_repo_mb: int = 200
    build_timeout: int = 600
    workers: int = 2

    @classmethod
    def from_env(cls) -> "Config":
        token = os.environ.get("GIT2URL_TOKEN", "")
        if len(token) < 16:
            raise SystemExit("Set GIT2URL_TOKEN to a random value of at least 16 characters")
        env = {
            "data_dir": Path(os.environ.get("GIT2URL_DATA_DIR", "data")),
            "registry": os.environ.get("GIT2URL_REGISTRY", cls.registry),
            "kube_context": os.environ.get("GIT2URL_KUBE_CONTEXT", cls.kube_context),
            "app_domain": os.environ.get("GIT2URL_APP_DOMAIN", cls.app_domain),
            "git_protocols": os.environ.get("GIT2URL_GIT_PROTOCOLS", cls.git_protocols),
        }
        return cls(token=token, **env)
