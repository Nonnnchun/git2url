"""Run a command and hand its output over line by line."""

import os
import signal
import subprocess
import threading
from collections.abc import Callable

Log = Callable[[str], None]

# Children get only what git, docker and kubectl need. In particular they
# never see GIT2URL_TOKEN.
PASS_THROUGH = (
    "PATH", "HOME", "LANG", "KUBECONFIG", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT",
    "XDG_RUNTIME_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "GIT_SSL_CAINFO",
)  # fmt: skip


class CommandError(Exception):
    """The command failed. The message is safe to show to the user."""


def run(
    command: list[str],
    log: Log = lambda line: None,
    *,
    timeout: int = 60,
    stdin: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Return everything the command printed. Raise CommandError if it fails."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        env={k: os.environ[k] for k in PASS_THROUGH if k in os.environ} | (env or {}),
        start_new_session=True,  # own process group, so a timeout kills children too
    )
    timed_out = threading.Event()

    def kill():
        timed_out.set()
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # finished at the same moment

    timer = threading.Timer(timeout, kill)
    timer.start()
    lines = []
    try:
        if stdin is not None:
            try:
                process.stdin.write(stdin)
                process.stdin.close()
            except BrokenPipeError:
                pass  # it exited early; the exit code below tells the story
        for line in process.stdout:
            lines.append(line)
            log(line.rstrip("\n"))
        code = process.wait()
    finally:
        timer.cancel()
        process.stdout.close()

    if timed_out.is_set():
        raise CommandError(f"{command[0]} took longer than {timeout}s and was stopped")
    if code != 0:
        last = next((line.strip() for line in reversed(lines) if line.strip()), "no output")
        raise CommandError(f"{command[0]} failed: {last}")
    return "".join(lines)
