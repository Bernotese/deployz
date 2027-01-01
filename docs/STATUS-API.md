# Status API for external dashboards

Read-only. Base URL: `https://deployz.<domain>`. Message texts are in German.

## Create a token

Dashboard → **System** → create a token with the role **status**, for all apps or one. The token (`dz_…`) is shown once
and stored as a hash; delete it there to revoke it. This role may only use the two endpoints below, everything else
answers 403.

## Requests

```
GET /api/v1/status/system
GET /api/v1/status/apps
Authorization: Bearer <token>
```

- No token in the URL. No redirects on API paths (a trailing `/` is a 404). Always use `https://`: on port 80 the proxy
  in front redirects to HTTPS.
- Responses come from the database only (about 0.01 s in the sandbox).
- Only reachable from the LAN networks allowed in the setup (default: 10.x and 192.168.x, **not** 172.16–31.x).

Errors: `{"error": {"code": "...", "message": "..."}}` with `unauthorized` (401), `forbidden` (403), `not_found` (404),
`method_not_allowed` (405), `internal_error` (500). Exception: if the proxy in front refuses the request (network not
allowed → 403, deployz not reachable → 502/404), the response is plain text. The rest of the REST API uses
`{"error": "...", "hint": "..."}`.

## GET /api/v1/status/system

| Field | Type | Meaning |
|---|---|---|
| `instance_id` | string | UUID, survives restarts and updates |
| `name` | string | `deployz` |
| `version`, `api_version` | string | e.g. `0.9.0`, `1` |
| `health.status` | `ok` \| `degraded` | `down` is never reported: deployz does not answer then |
| `health.message` | string \| null | disk almost full, test runner not ready, certificate missing, monitoring stopped |
| `update` | null | deployz does not check for its own updates |

## GET /api/v1/status/apps

`{"apps": [...]}` with **one entry per app and environment**. PROD is always listed, DEV once something was or is being
deployed there. All fields are always present.

| Field | Type | Meaning |
|---|---|---|
| `id` | string | `<uuid>:<prod\|dev>`, stable across deployments. Deleting and registering again gives a new ID |
| `name` | string | app name, DEV with the suffix ` (dev)` |
| `description`, `icon` | string \| null | optional, from `deployz.yaml` |
| `group` | `prod` \| `dev` | environment |
| `url` | string \| null | address of the app; null if not deployed or unknown |
| `manage_url` | string \| null | page of the app in deployz; null without a domain |
| `icon_url` | null | not available |
| `status` | `running` `deploying` `degraded` `stopped` `failed` `unknown` | see below |
| `health` | `{status, message, checked_at}` | `healthy` `unhealthy` `unknown` `none` |
| `version` | string \| null | deployed tag, branch or commit |
| `image`, `commit` | string \| null | image name and full commit SHA |
| `update` | `{available, version}` \| null | PROD only: `true` if a newer, tested version is ready; `false` if PROD is the newest release (with automatic tags); otherwise null |
| `last_deployment` | `{status, version, started_at, finished_at}` \| null | status `queued` `running` `succeeded` `failed`; `started_at` is the time of queueing |
| `host` | string \| null | address of the server, if given in the setup |

**status**

- `deploying`: a deploy, promotion or rollback is running or waiting.
- `running`: the last health check succeeded. A failed update with the old version still running stays `running` and
  shows in `last_deployment.status = failed`.
- `degraded`: the container runs, the health check fails.
- `failed`: the container is not running, or the first deployment failed.
- `stopped`: stopped in deployz.
- `unknown`: never deployed, or no check in the last 5 minutes (e.g. right after a start).

**health.status** is `none` if the app has no health check in `deployz.yaml` (deployz then only checks whether `/`
answers; if that fails it is `unhealthy`).

Times are ISO 8601 in UTC. Within v1 fields are only added.

## Sample responses

Real responses of a test run with the demo app; `degraded` because the test runner was not signed in there.

`GET /api/v1/status/system`

```json
{
  "instance_id": "d57ea69d-0d03-461a-85ba-5b5e2fb714f0",
  "name": "deployz",
  "version": "0.2.0",
  "api_version": "1",
  "health": {
    "status": "degraded",
    "message": "Test-Runner ist nicht bereit, Releases werden nicht getestet."
  },
  "update": null
}
```

`GET /api/v1/status/apps`

```json
{
  "apps": [
    {
      "id": "23ebd2de1e1346e9963d7a841916b401:dev",
      "name": "demo (dev)",
      "description": "Small todo list",
      "group": "dev",
      "url": "http://demo-dev.apps.test",
      "manage_url": "http://deployz.apps.test/ui/apps/demo",
      "icon_url": null,
      "icon": "todoist",
      "status": "running",
      "health": {
        "status": "healthy",
        "message": "Health-Check erfolgreich.",
        "checked_at": "2026-12-31T02:00:25Z"
      },
      "version": "v1.1.0",
      "image": "deployz/demo:02ff7cfda3fc332d0a90509e27a503055f1cfab8",
      "commit": "02ff7cfda3fc332d0a90509e27a503055f1cfab8",
      "update": null,
      "last_deployment": {
        "status": "succeeded",
        "version": "v1.1.0",
        "started_at": "2026-12-31T01:59:29Z",
        "finished_at": "2026-12-31T01:59:36Z"
      },
      "host": null
    },
    {
      "id": "23ebd2de1e1346e9963d7a841916b401:prod",
      "name": "demo",
      "description": "Small todo list",
      "group": "prod",
      "url": "http://demo.apps.test",
      "manage_url": "http://deployz.apps.test/ui/apps/demo",
      "icon_url": null,
      "icon": "todoist",
      "status": "running",
      "health": {
        "status": "healthy",
        "message": "Health-Check erfolgreich.",
        "checked_at": "2026-12-31T02:00:26Z"
      },
      "version": "v1.1.0",
      "image": "deployz/demo:02ff7cfda3fc332d0a90509e27a503055f1cfab8",
      "commit": "02ff7cfda3fc332d0a90509e27a503055f1cfab8",
      "update": {
        "available": false,
        "version": null
      },
      "last_deployment": {
        "status": "succeeded",
        "version": "v1.1.0",
        "started_at": "2026-12-31T01:59:37Z",
        "finished_at": "2026-12-31T01:59:43Z"
      },
      "host": null
    }
  ]
}
```
