"""Work out how to run a repository, and write a Dockerfile if it has none.

The contract with every app is the one Heroku made popular:
listen on 0.0.0.0, on the port in $PORT.
"""

import json
from dataclasses import dataclass
from pathlib import Path

PORT = 8080


class UnknownStack(Exception):
    pass


@dataclass(frozen=True)
class Plan:
    stack: str
    dockerfile: str | None  # None: use the one in the repository


def read(repo: Path, name: str) -> str | None:
    """Read a file from the repo root, or None if it isn't there.

    A repo may contain a symlink such as Procfile -> /etc/shadow, so anything
    that resolves outside the clone counts as missing.
    """
    path = repo / name
    if not path.is_file() or not path.resolve().is_relative_to(repo.resolve()):
        return None
    return path.read_text(errors="replace")


def procfile_web(repo: Path) -> str | None:
    for line in (read(repo, "Procfile") or "").splitlines():
        kind, _, command = line.partition(":")
        if kind.strip() == "web" and command.strip():
            return command.strip()
    return None


def shell_cmd(command: str) -> str:
    # JSON form, so quotes in the command can't break out of the instruction.
    return f"CMD {json.dumps(['sh', '-c', command])}"


def detect(repo: Path) -> Plan:
    if read(repo, "Dockerfile") is not None:
        return Plan("dockerfile", None)

    web = procfile_web(repo)
    if read(repo, "requirements.txt") is not None:
        script = next((f for f in ("main.py", "app.py") if read(repo, f) is not None), None)
        if not web and not script:
            raise UnknownStack("Python app found. Add main.py, app.py or a Procfile to start it.")
        return Plan("python", python(web or f"python {script}"))

    package = read(repo, "package.json")
    if package is not None:
        try:
            has_start = bool(json.loads(package).get("scripts", {}).get("start"))
        except (ValueError, AttributeError):
            raise UnknownStack("package.json is not valid JSON") from None
        if not web and not has_start:
            raise UnknownStack('Node app found. Add a "start" script or a Procfile to start it.')
        return Plan("node", node(web or "npm start", read(repo, "package-lock.json") is not None))

    if read(repo, "index.html") is not None:
        return Plan("static", static())

    raise UnknownStack(
        "Could not tell how to run this. Add one of: Dockerfile, requirements.txt, "
        "package.json, index.html."
    )


def python(command: str) -> str:
    return f"""\
FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
{shell_cmd(command)}
"""


def node(command: str, locked: bool) -> str:
    install = "npm ci" if locked else "npm install"
    return f"""\
FROM node:22-slim
WORKDIR /app
ENV NODE_ENV=production npm_config_cache=/tmp/.npm
COPY package*.json ./
RUN {install}
COPY . .
{shell_cmd(command)}
"""


def static() -> str:
    return f"""\
FROM busybox:1.37
COPY . /www
CMD ["httpd", "-f", "-p", "{PORT}", "-h", "/www"]
"""
