# Spikes (throwaway code)

Requires `docker network create spike-edge`

- `compose.yaml`: a naive update with `BROKEN=1` takes the app offline
- `bluegreen.sh`: switches only after a successful health check
- `agent-test.sh`: Claude Code tests the defective app (after `bluegreen.sh`, needs a login)
