"""Turn a cloned repository into an image in the registry."""

import json
import tempfile
from pathlib import Path

from .config import Config
from .detect import Plan
from .shell import Log, run


def build(app: str, sha: str, repo: Path, plan: Plan, config: Config, log: Log) -> str:
    """Build and push. Returns the image pinned by digest.

    A tag can be moved to another image later. A digest cannot, so a rollback
    always brings back exactly what ran before.
    """
    name = f"{config.registry}/{app}"
    with tempfile.TemporaryDirectory() as scratch:
        dockerfile = repo / "Dockerfile"
        if plan.dockerfile is not None:
            dockerfile = Path(scratch) / "Dockerfile"
            dockerfile.write_text(plan.dockerfile)
        metadata = Path(scratch) / "metadata.json"
        run(
            [
                "docker", "build", "--push", "--provenance=false", "--progress=plain",
                f"--metadata-file={metadata}",
                f"--file={dockerfile}",
                f"--tag={name}:{sha[:12]}",
                f"--label=org.opencontainers.image.revision={sha}",
                str(repo),
            ],
            log,
            timeout=config.build_timeout,
        )  # fmt: skip
        digest = json.loads(metadata.read_text())["containerimage.digest"]
    return f"{name}@{digest}"
