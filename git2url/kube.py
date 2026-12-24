"""Everything that talks to Kubernetes."""

import base64
import json

from .config import Config
from .detect import PORT
from .shell import CommandError, Log, run

INGRESS_NAMESPACE = "traefik"
PRIVATE_NETWORKS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"]


def namespace(app: str) -> str:
    return f"app-{app}"


def isolation(app: str) -> list[dict]:
    """The fence around one app: its own namespace, limits and firewall."""
    ns = {"namespace": namespace(app)}
    return [
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": namespace(app),
                "labels": {
                    "app.kubernetes.io/managed-by": "git2url",
                    # The API server rejects pods that ask for root or host access.
                    "pod-security.kubernetes.io/enforce": "restricted",
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "ResourceQuota",
            "metadata": {"name": "limits", **ns},
            "spec": {"hard": {"pods": "4", "limits.cpu": "2", "limits.memory": "1Gi"}},
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "fence", **ns},
            "spec": {
                "podSelector": {},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [
                    {
                        "from": [{"namespaceSelector": name_is(INGRESS_NAMESPACE)}],
                        "ports": [{"port": PORT}],
                    }
                ],
                "egress": [
                    {
                        "to": [{"namespaceSelector": name_is("kube-system")}],
                        "ports": [{"port": 53, "protocol": p} for p in ("UDP", "TCP")],
                    },
                    # The internet, but not other apps or the machine's own network.
                    {"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": PRIVATE_NETWORKS}}]},
                ],
            },
        },
    ]


def name_is(value: str) -> dict:
    return {"matchLabels": {"kubernetes.io/metadata.name": value}}


def workload(app: str, image: str, sha: str, deployment_id: int, host: str) -> list[dict]:
    """The running app and its public address."""
    ns = {"namespace": namespace(app)}
    selector = {"app": app}
    trace = {"git2url/deployment": str(deployment_id), "git2url/commit": sha[:12]}
    return [
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "web", **ns, "labels": trace},
            "spec": {
                "replicas": 1,
                "progressDeadlineSeconds": 60,
                "revisionHistoryLimit": 2,
                "selector": {"matchLabels": selector},
                # Old pod keeps serving until the new one is ready.
                "strategy": {"rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1}},
                "template": {
                    # The deployment id changes every time, so new settings restart the pod too.
                    "metadata": {"labels": selector | trace},
                    "spec": {
                        "automountServiceAccountToken": False,
                        # Includes the preStop pause. Many small apps ignore SIGTERM.
                        "terminationGracePeriodSeconds": 15,
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": 10001,
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "containers": [
                            {
                                "name": "web",
                                "image": image,
                                "ports": [{"containerPort": PORT}],
                                "env": [
                                    {"name": "PORT", "value": str(PORT)},
                                    {"name": "HOME", "value": "/tmp"},  # noqa: S108
                                ],
                                "envFrom": [{"secretRef": {"name": "env", "optional": True}}],
                                "readinessProbe": {
                                    "tcpSocket": {"port": PORT},
                                    "periodSeconds": 2,
                                },
                                # Traefik needs a moment to stop sending traffic here.
                                "lifecycle": {"preStop": {"sleep": {"seconds": 5}}},
                                "resources": {
                                    "requests": {"cpu": "50m", "memory": "64Mi"},
                                    "limits": {"cpu": "500m", "memory": "256Mi"},
                                },
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                            }
                        ],
                    },
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "web", **ns},
            "spec": {"selector": selector, "ports": [{"port": 80, "targetPort": PORT}]},
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "Ingress",
            "metadata": {"name": "web", **ns},
            "spec": {
                "ingressClassName": "traefik",
                "rules": [
                    {
                        "host": host,
                        "http": {
                            "paths": [
                                {
                                    "path": "/",
                                    "pathType": "Prefix",
                                    "backend": {"service": {"name": "web", "port": {"number": 80}}},
                                }
                            ]
                        },
                    }
                ],
            },
        },
    ]


class Kube:
    def __init__(self, config: Config):
        self.config = config

    def kubectl(self, *args: str, log: Log = lambda line: None, **kwargs) -> str:
        return run(["kubectl", f"--context={self.config.kube_context}", *args], log, **kwargs)

    def apply(self, objects: list[dict], log: Log = lambda line: None) -> None:
        # Server-side apply keeps no copy of the object in an annotation,
        # which would put secret values in a second place.
        self.kubectl(
            "apply", "--server-side", "--force-conflicts", "--field-manager=git2url", "-f", "-",
            stdin=json.dumps({"apiVersion": "v1", "kind": "List", "items": objects}),
            log=log,
        )  # fmt: skip

    def deploy(self, app: str, image: str, sha: str, deployment_id: int, log: Log) -> None:
        """Roll out and wait. Raises CommandError if the new version never gets ready."""
        host = f"{app}.{self.config.app_domain.split(':')[0]}"
        self.wait_until_deleted(app, log)
        self.apply(isolation(app), log)
        self.apply(workload(app, image, sha, deployment_id, host), log)
        try:
            self.kubectl(
                "rollout", "status", "deployment/web", f"--namespace={namespace(app)}",
                "--timeout=90s", log=log, timeout=100,
            )  # fmt: skip
        except CommandError:
            self.explain(app, deployment_id, log)
            raise CommandError(
                f"The app did not start. Does it listen on 0.0.0.0 port {PORT} ($PORT)?"
            ) from None

    def explain(self, app: str, deployment_id: int, log: Log) -> None:
        """Copy what the broken pod said into the deployment log."""
        where = [f"--namespace={namespace(app)}", f"--selector=git2url/deployment={deployment_id}"]
        for title, command in (
            ("pod status", ["get", "pods", *where]),
            ("app output", ["logs", *where, "--tail=30"]),
        ):
            log(f"--- {title} ---")
            try:
                self.kubectl(*command, log=log)
            except CommandError:
                pass  # the lines are already in the log, and the rollout error matters more

    def remove_workload(self, app: str) -> None:
        self.kubectl("delete", "deployment/web", f"--namespace={namespace(app)}")

    def env_keys(self, app: str) -> list[str]:
        """Names only. Values never leave the cluster."""
        out = self.kubectl(
            "get", "secret/env", f"--namespace={namespace(app)}", "--ignore-not-found",
            "--output=go-template={{range $k, $v := .data}}{{$k}}{{\"\\n\"}}{{end}}",
        )  # fmt: skip
        return out.split()

    def set_env(self, app: str, values: dict[str, str]) -> None:
        """Replace all settings of the app."""
        data = {k: base64.b64encode(v.encode()).decode() for k, v in values.items()}
        secret = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "env", "namespace": namespace(app)},
            "data": data,
        }
        self.apply([*isolation(app), secret])

    def delete_app(self, app: str) -> None:
        """Take the URL down now, and let Kubernetes delete the rest in the background."""
        self.kubectl("delete", "ingress/web", f"--namespace={namespace(app)}", "--ignore-not-found")
        name = f"namespace/{namespace(app)}"
        self.kubectl("delete", name, "--ignore-not-found", "--wait=false")

    def wait_until_deleted(self, app: str, log: Log) -> None:
        """If an app with this name was just deleted, let that finish first."""
        name = f"namespace/{namespace(app)}"
        phase = self.kubectl("get", name, "--ignore-not-found", "--output=jsonpath={.status.phase}")
        if phase == "Terminating":
            log("waiting for the deleted app with the same name to disappear")
            self.kubectl("wait", "--for=delete", name, "--timeout=90s", timeout=100)
