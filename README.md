# deployz

Self-hosted deployments for Docker apps, built for people and AI agents. deployz takes a release, deploys it to DEV,
lets an agent test it like a user, files defects as issues, brings good releases to PROD and monitors them.
Use it through the dashboard, REST or MCP.

- [Install and test](docs/INSTALL.md)
- [Architecture and security](docs/ARCHITECTURE.md)
- [Releases: what may reach DEV and PROD](docs/RELEASES.md)
- [DEV as the test pipeline for pull requests](docs/PIPELINE.md)
- [Bundled Git server (Forgejo), moving from GitLab](docs/FORGEJO.md)
- [Generated secrets and credentials](docs/SECRETS.md)
- [Status API for external dashboards](docs/STATUS-API.md)

The dashboard, the setup dialog and messages are in German.

## Quick start

```sh
docker compose up -d --build
docker compose exec core deployz setup              # domain, Cloudflare, Git server, password; prints the admin token
docker compose exec -it runner claude auth login    # Claude subscription for the test agent
```

Dashboard: `https://deployz.<domain>` · API docs: `/docs` · MCP: `/mcp`

Without a domain: set `DEPLOYZ_BIND=<LAN address>` in `.env`. The dashboard then uses port 8080 and apps use fixed
ports, without HTTPS.

## Configuration

- **Domain, tokens, networks, passwords:** entered in `deployz setup`, stored in the data volume (tokens encrypted).
  Nothing of this belongs in the repository.
- **Ports, host names, production branch:** optional in `.env`, see [.env.example](.env.example).
- **Per app:** `deployz.yaml` in the app's repository, values and secrets in the dashboard.

## Telegram

Notifications cover PROD only: deployed, updated, rolled back, failed update, errors and outages. Set it up in the
dashboard under **System → Telegram**: create a bot with `@BotFather`, store the token, write to the bot (in groups
add the bot and send `/start`), search for chats, store the chat ID, send a test.

## Not available yet

- Compose files of the apps themselves (only a `Dockerfile` plus `deployz.yaml`)
- Screenshots in test reports
- Stored, deterministic regression tests (the agent checks fixed defects again)
- Copying backups off the VM (archives are in `/var/backups/deployz`)
- WebSockets in the agent test unless a real certificate is active

## Development

```sh
uv venv && uv pip install -e . pytest httpx
.venv/bin/python -m pytest              # includes tests with real Docker
bash tests/acceptance.sh                # releases, blue/green, rollback through Traefik
bash tests/acceptance_web.sh            # dashboard in a real browser
bash tests/acceptance_watch.sh          # PROD monitoring and automatic rollback
bash tests/acceptance_secrets.sh        # generated secrets
bash tests/acceptance_checks.sh         # the app's own tests before DEV
bash tests/acceptance_status.sh         # status API
bash tests/acceptance_forgejo.sh        # bundled Git server including restore
bash tests/acceptance_agent.sh          # agent: clone, pull request, merge, tag with real Git
bash tests/acceptance_runner.sh         # isolation of the runner
bash tests/acceptance_test.sh           # agent test (needs a Claude login)
bash tests/acceptance_mcp.sh            # rollout by Claude Code via MCP (needs a Claude login)
```

GitHub Actions runs everything except the last two for every pull request and every push to `main`. Comments,
documentation and commit messages are in English.
