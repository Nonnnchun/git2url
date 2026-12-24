# git2url

[![ci](https://github.com/Nonnnchun/git2url/actions/workflows/ci.yml/badge.svg)](https://github.com/Nonnnchun/git2url/actions/workflows/ci.yml)

Paste a Git link, get a running URL. A small deploy platform on Kubernetes that you can run on a laptop.

Students in my department know how to write an app. Putting it online is a different skill: Dockerfiles, registries, manifests, ingress. git2url does that part, and shows every step so you can learn from it.

![Deployments, with a failed one and a rollback](docs/img/ui.png)

## Run it

Needs Docker, [kind](https://kind.sigs.k8s.io) 0.27+, kubectl, git and Python 3.10+ with venv. On Windows, use WSL2.

```bash
scripts/up.sh      # cluster, image registry and ingress, about 2 minutes
scripts/run.sh     # prints a link with your login token
```

Open the link, paste a repository, and visit `http://<name>.localhost:8081`. `scripts/down.sh` removes everything.

### What your repository needs

It must listen on `0.0.0.0`, on the port in `$PORT`.

| Found in the repo root | How it runs |
|---|---|
| `Dockerfile` | Built as it is. The container runs as user 10001, not root |
| `requirements.txt` | `web:` line in `Procfile`, or `main.py`, or `app.py` |
| `package.json` | `web:` line in `Procfile`, or the `start` script |
| `index.html` | Static site |

## What happens to a push

```mermaid
flowchart LR
  gh[GitHub push] -- signed webhook --> api[API]
  ui[Web page] --> api
  api --> q[(SQLite<br/>queue and history)]
  q --> w[worker]
  subgraph pipeline
    w --> clone --> detect --> build --> release
  end
  build -- image@sha256 --> reg[(registry)]
  release -- server-side apply --> k8s[Kubernetes]
  reg --> k8s
  k8s --> url[app.localhost]
```

If the new version isn't ready in 60 seconds, git2url copies the app's own error into the log and puts the last good version back. Visitors never see the broken one.

## Checked end to end

[`tests/e2e/run.py`](tests/e2e/run.py) drives the real server, real Docker and a real cluster, on every push:

- Static, Python and Node repositories come up from a link
- A signed push releases v2 while a visitor loads the page non-stop: **0 failed requests**
- A push that crashes on start is rejected, v2 stays up, and the log shows why
- Rollback runs the exact old image again, with no rebuild
- One app cannot open a connection to another
- Settings reach the app, and the API only ever returns their names

The unit tests cover the rest: `pytest`.

## Decisions

| Choice | Why | Cost |
|---|---|---|
| Deploy by digest, not tag | A tag can move. A digest is always the same image, so rollback is exact | Image names are unreadable, so pods also carry the commit as a label |
| SQLite as the job queue | Jobs survive a restart, and there is nothing else to run | One server only |
| Newest push wins | Five quick pushes build once, not five times | Skipped commits never run |
| One namespace per app | Limits, firewall and delete all work on one unit | More objects in the cluster |
| Settings live only in a Kubernetes Secret | One place to protect, never in SQLite or logs | Lost if the cluster is deleted |

More detail on two of these: [docs/design.md](docs/design.md).

## Security

Running strangers' code is the whole job, so each app is fenced in:

- **Links:** https to GitHub or GitLab only, so the server can't be pointed at its own network
- **Pods:** not root, no extra privileges, CPU and memory limits, no Kubernetes credentials. The API server enforces this with the `restricted` Pod Security level
- **Network:** apps can reach the internet, but not each other or private addresses
- **Webhooks:** HMAC signature checked before the body is parsed
- **API:** every route needs a token. A test walks the route list, so a new route can't be forgotten

## Limits

- **Builds are not sandboxed.** A `RUN` line in someone's Dockerfile runs on your Docker daemon, with network access. Only deploy repositories you trust. The next step would be rootless BuildKit inside the cluster.
- Traefik can read every app's settings, because it won't route without permission to list Secrets.
- Public repositories only. One user, one token, no HTTPS.
- GitHub can't reach a laptop, so test webhooks with [`gh webhook forward`](https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/using-the-github-cli-to-forward-webhooks-for-testing).
- No databases or file storage yet. Files an app writes are lost on restart.

## API

Send `Authorization: Bearer <token>`. Interactive docs are at `/docs`.

| | |
|---|---|
| `POST /api/apps` | `{"name", "repo_url", "branch"?}`: create and deploy. Shows the webhook secret once |
| `POST /api/apps/{name}/deploy` | Deploy the newest commit |
| `POST /api/apps/{name}/rollback` | `{"deployment_id"}` |
| `PUT /api/apps/{name}/env` | Replace all settings, then restart the app |
| `GET /api/deployments/{id}?after=N` | Status, step times and log lines after N |
| `POST /hooks/github/{name}` | GitHub push webhook |
| `GET /metrics` | Prometheus: results and time per step |
