# Design notes

## A release that fails must change nothing

The order matters:

1. Apply the new version with `maxUnavailable: 0`. Kubernetes starts the new pod next to the old one.
2. Wait for the new pod to be ready. The old one still gets all the traffic.
3. Ready: Kubernetes moves traffic, then stops the old pod. A 5-second `preStop` pause gives Traefik time to notice, so no request goes to a pod that is shutting down.
4. Not ready in 60 seconds: copy the pod status and app output into the log, then apply the last live version again.

Step 4 applies the recorded image and commit from SQLite instead of calling `kubectl rollout undo`. Undo goes to "whatever was before", which can be another failed version. The database knows which one really worked.

## The queue is one SQL query

`Store.claim()` picks the next job. Two rules live inside it:

- **An app never has two deployments running.** Otherwise two releases could finish in the wrong order and leave the older one live.
- **The newest waiting job wins.** The older ones are marked `skipped`.

Different apps don't wait for each other. There are two workers.

If git2url crashes, a job marked `running` has nobody working on it. On start, `Store.recover()` marks those as failed. Queued jobs simply continue.

## Why the server never builds a shell command

The repository link, branch and `Procfile` all come from outside.

- Commands run as argument lists, without a shell.
- `git clone` gets the link after `--`, so it can't be read as an option.
- The `Procfile` line goes into the generated Dockerfile as a JSON string, so a quote or newline can't add another instruction.
- Files are read only if they really are inside the clone. A repo can contain a symlink called `Procfile` that points at `/etc/shadow`.
