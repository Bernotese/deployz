# Bundled Git server (Forgejo)

deployz can run a lightweight Forgejo next to itself, so that app repositories, pull requests and issues need no other
platform. GitLab and Forgejo can be used at the same time; the repository URL of an app decides which one applies, and
each token is only sent to its own platform.

## Set up

`deployz setup` offers to install it. On an existing installation:

```sh
sudo docker compose exec core deployz forgejo
```

deployz downloads Forgejo 15 (LTS), starts it at `https://git.<domain>` and creates: your account (`deployz-admin`,
the password is shown once and must be changed at the first sign-in), the user `deployz` without admin rights plus its
token, and the organization `apps`. DNS and certificate come from the existing wildcard. The same command installs
updates of Forgejo 15 later.

Forgejo is a separate Compose project (`deployz-git`) and keeps running when deployz is stopped. It is only reachable
from the LAN networks that may open the dashboard; apps and the test agent cannot reach it. SSH, registration and
Actions are disabled, and nothing is visible without signing in.

Choose a different host name with `DEPLOYZ_GIT_HOST` **before** setting it up.

### Backup

A daily archive is stored on the VM in `/var/backups/deployz/_forgejo/`, the last five are kept. Forgejo is paused
briefly. The archive contains credentials, so the folder is only readable by root. The apps' backups are next to it
(`<app>/<env>/`). Change the folder with `DEPLOYZ_BACKUP_DIR` in `.env`; move existing files there yourself.

**The folder is on the same VM:** include the VM in your hypervisor's backups or copy the folder elsewhere.

Create one right now: `sudo docker compose exec core deployz forgejo --backup`

Restore; the current state is saved next to it as `vorher-….tgz` first, if it still exists:

```sh
sudo ls /var/backups/deployz/_forgejo
sudo docker compose exec core deployz forgejo --restore <ARCHIVE>
```

## Agents: one token for everything

Agents need no account in Forgejo, only their deployz token (role `deploy-dev`, ideally limited to their app). Git uses
`https://deployz.<domain>/git/<app>.git` with any user name and the token as the password.

| MCP | REST | Role |
|---|---|---|
| `setup_repo(app)` | `POST /api/v1/apps/{app}/repo` | admin |
| `list_pulls(app)` | `GET /api/v1/apps/{app}/pulls` | read |
| `create_pull(app, branch, title, description)` | `POST /api/v1/apps/{app}/pulls` | deploy-dev |
| `show_pull(app, number)` with diff, `sha`, `check` | `GET /api/v1/apps/{app}/pulls/{number}` | read |
| `merge_pull(app, number, sha)` | `POST /api/v1/apps/{app}/pulls/{number}/merge` | deploy-dev |

Flow: push a branch, open a pull request, wait until `check.state` is `success` ([PIPELINE.md](PIPELINE.md)), merge
with the `sha` shown, push the tag `vX.Y.Z` on `main`, approve PROD.

**Protected:** no token can push to `main` directly, and only the reviewed state with a green status is merged.
**Not protected:** an agent with `deploy-dev` can merge and tag its own pull request. The gate before PROD is approval
plus tokens without `promote`. In Forgejo every push appears as the user `deployz`; the activity page in deployz shows
which token it was.

## Create or move repositories

```sh
sudo docker compose exec core deployz repo myapp     # one app
sudo docker compose exec core deployz repo --all     # all apps that still live elsewhere
```

For a new app this creates the repository and registers the app. If the app is still on GitLab, deployz copies code,
tags, issues and labels with the stored GitLab token, compares all branches and tags and only then switches the app.
If anything fails, the app stays on GitLab. GitLab itself is not changed: archive the old project afterwards so that
nobody pushes there any more. Open merge requests are not copied, so finish them first.

Instances, data, secrets and releases stay. Issue numbers are kept if the issue with the same number has the same
title at the new place; other open findings are reported again.

## Use another Forgejo

`deployz setup` asks for its URL and a token (`repository` and `issue`, read and write) if you decline the bundled one.
