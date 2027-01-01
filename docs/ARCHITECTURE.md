# Architecture

## Overview

```mermaid
flowchart LR
  subgraph Host["Development machine"]
    DEV["You + coding agent"]
  end
  subgraph VM["VM"]
    CORE["deployz-core<br/>REST · MCP · dashboard · jobs"]
    RUN["deployz-runner<br/>Claude Code + Playwright"]
    TR["Traefik"]
    GIT["Forgejo (optional)"]
    APPS["Apps: DEV and PROD"]
  end
  CF["Cloudflare DNS"]
  DEV -->|Git, MCP, REST| CORE
  CORE -->|tags, pull requests, issues| GIT
  CORE -->|Docker| APPS
  CORE -->|test job| RUN
  RUN -->|browser| APPS
  TR -->|DNS challenge| CF
  TR -->|"HTTPS *.example.com"| APPS
```

| Part | May | Must not |
|---|---|---|
| `core` (deterministic, no AI) | control Docker, write routes, create issues, store state | decide whether code is good |
| `runner` (AI) | use the app in a browser, read its logs, return findings | Docker socket, deployments, Git tokens, secrets |

Deploys, rollbacks and monitoring therefore keep working when Claude is unavailable or its limit is reached; a
release then waits for its test.

Out of scope: apps without Docker, Kubernetes, several target VMs, fixing code automatically.

## Flow of a release

1. **Trigger:** a version tag or an open pull request (deployz polls, no inbound access needed), or
   `POST /api/v1/releases`. The same commit twice is one release.
2. **Build:** once, tagged with the commit SHA. The **same image** goes to DEV and PROD. The app's own tests run in it.
3. **DEV:** own data, own secrets, optional seed command.
4. **Test:** smoke test without AI, then the agent. A blocking finding must be reproduced in a second, fresh run.
   An aborted test never counts as passed. Passed means "nothing found", not "free of defects".
5. **Defects:** issues in the app's repository, the release is blocked. The fix arrives as a new tag; known findings
   are checked again and their issues closed.
6. **PROD:** backup, start the new version next to the old one, health check, switch the route, stop the old one.

Which releases may reach PROD: [RELEASES.md](RELEASES.md).

## Contract with app repositories

A `Dockerfile` and a `deployz.yaml`, in the root or a subfolder:

```yaml
name: todo
web:                      # stateless, replaced blue/green
  build: .
  port: 8000              # listen on 0.0.0.0
  health: /health
services:                 # optional, permanent, e.g. a database
  db: {image: "postgres:17", volume: /var/lib/postgresql/data}
volumes: []               # persistent paths of the web app
strategy: blue-green      # or recreate
seed: "python seed.py"    # DEV only
env: [DATABASE_URL]       # values are set in deployz
test:
  goals: ["Create, complete and delete a todo"]
  block_on: medium        # no PROD from this severity on
resources: {memory: 512m, cpus: 1}
```

Also available: `secrets` and `test.login` ([SECRETS.md](SECRETS.md)), `checks` ([PIPELINE.md](PIPELINE.md)),
`description` and `icon` ([STATUS-API.md](STATUS-API.md)). deployz generates the Compose files from this.

**Data:** with blue/green the old and new version briefly share a database, so migrations must be backward
compatible. Apps with SQLite or a single writer use `recreate` (short interruption). A rollback only reverts **code**;
the backup taken before every promotion is never restored automatically.

## Domain, certificate and routing

- Traefik obtains a wildcard certificate from Let's Encrypt through a Cloudflare DNS challenge and renews it. This
  needs no access from the internet.
- `<app>.example.com` is PROD, `<app>-dev.example.com` DEV. Names that already have a DNS record are refused.
- Routes are files, replaced atomically. Traefik has no Docker socket.
- DEV, dashboard and Forgejo are only reachable from the configured LAN networks.

## Monitoring of PROD

Every minute without AI: health, restarts, out of memory, 5xx rate, error lines in the log. An agent is only asked to
word new findings. An outage right after a release triggers a rollback. Equal errors are grouped. Optional: a daily,
read-only walk through the app by the agent.

## Interfaces

One service layer, three surfaces: REST (`/api/v1`, OpenAPI at `/docs`), MCP (`/mcp`, streamable HTTP) and the
dashboard. Long actions return a job ID at once.

| Role | May |
|---|---|
| `status` | only the [status API](STATUS-API.md) |
| `read` | read, including logs; fetch code |
| `deploy-dev` | create releases, test, control DEV, push code, merge green pull requests |
| `promote` | also PROD: promote, roll back |
| `admin` | everything, including registering and deleting apps |

Tokens can be limited to one app. They are stored as hashes and shown once.

## Claude subscription

Anthropic does not allow third-party applications to offer their own Claude login or to collect, store or pass on
subscription tokens ([legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)). deployz therefore
runs the **unmodified** Claude Code program in the runner container, and you sign in there yourself. deployz never
reads or transmits that token. Alternative: `ANTHROPIC_API_KEY` in `runner.env`. Clarify the terms with Anthropic
before you serve other users. Test runs share the limit of your subscription.

## Security

- The Docker socket is effectively root on the VM. Only `core` has it; use the VM for deployz only.
- App contents and logs are **untrusted** for the test agent (prompt injection). It only has a browser and the log of
  the app under test, no deploy rights and no internet except the Claude API. `core` validates its output and creates
  the issues itself.
- Separate network per app and environment, resource limits per container.
- Secrets are encrypted at rest and masked in logs and issues.
- App builds run on the VM's Docker engine. That is fine for your own apps; foreign repositories need stronger isolation.

## Technology

Python 3.13, FastAPI, SQLite, Jinja templates without JavaScript, Docker Engine with Compose, Traefik (file
provider), Claude Code with Playwright MCP. The risky assumptions were tried out first, see `spikes/`.
