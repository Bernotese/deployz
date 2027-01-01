"""Generates the Traefik configuration. JSON is valid YAML."""
import json
import os
import socket
from pathlib import Path

from .config import DNS_DELAY

STAGING_CA = "https://acme-staging-v02.api.letsencrypt.org/directory"
# Without 172.16.0.0/12: Docker assigns app networks from it, and those must not count as LAN.
PRIVATE_RANGES = ["127.0.0.0/8", "10.0.0.0/8", "192.168.0.0/16", "fc00::/7", "::1/128"]


def own_addresses() -> list[str]:
    """Addresses of this container (core) in its networks."""
    try:
        found = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        return ["127.0.0.1/32"]
    return sorted(f"{address}/32" for address in found)


def _write(path: Path, data: dict | str, mode: int = 0o644) -> bool:
    """Replace atomically. Returns True if the content changed."""
    text = data if isinstance(data, str) else json.dumps(data, indent=1)
    if path.exists() and path.read_text() == text:
        return False
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(tmp, path)
    return True


class Traefik:
    def __init__(self, directory: Path):
        self.dir = directory
        self.routes = directory / "routes"
        self.routes.mkdir(parents=True, exist_ok=True)

    def write_static(self, domain: str, tls: str, email: str) -> bool:
        entry = {"web": {"address": ":80"}, "internal": {"address": ":8081"}}
        config = {
            "entryPoints": entry,
            "providers": {"file": {"directory": str(self.routes), "watch": True}},
            "accessLog": {"filePath": str(self.dir / "access.log"), "format": "json",
                          "filters": {"statusCodes": ["500-599"]}},
        }
        if domain and tls != "off":
            entry["websecure"] = {"address": ":443"}
            entry["web"]["http"] = {"redirections": {"entryPoint": {"to": "websecure", "scheme": "https"}}}
            acme = {"email": email, "storage": str(self.dir / f"acme-{tls}.json"),
                    # No pre-check, fixed delay instead: routers that intercept DNS return stale answers otherwise.
                    "dnsChallenge": {"provider": "cloudflare",
                                     "propagation": {"disableChecks": True, "delayBeforeChecks": DNS_DELAY}}}
            if tls == "staging":
                acme["caServer"] = STAGING_CA
            config["certificatesResolvers"] = {"le": {"acme": acme}}
        return _write(self.dir / "traefik.yml", config)

    def write_token(self, token: str) -> bool:
        return _write(self.dir / "cf_token", token, 0o600)

    def certificates(self, tls: str) -> list[str]:
        file = self.dir / f"acme-{tls}.json"
        if not file.exists() or not file.read_text().strip():
            return []
        certs = (json.loads(file.read_text()).get("le") or {}).get("Certificates") or []
        return [c["domain"]["main"] for c in certs]

    def _route(self, name: str, host: str, url: str, entry: str, tls: str | None, domain: str,
               lan: list[str] | None):
        router = {"rule": f"Host(`{host}`)", "service": name, "entryPoints": [entry]}
        http = {"routers": {name: router}, "services": {name: {"loadBalancer": {"servers": [{"url": url}]}}}}
        if tls:
            router["tls"] = {"certResolver": "le", "domains": [{"main": domain, "sans": [f"*.{domain}"]}]}
        if lan:
            router["middlewares"] = [f"{name}-lan"]
            http["middlewares"] = {f"{name}-lan": {"ipAllowList": {"sourceRange": lan}}}
        _write(self.routes / f"{name}.yml", {"http": http})

    def route(self, name: str, host: str, url: str, domain: str, tls: str, lan: list[str] | None,
              internal_only: list[str] | None = None):
        """Public route (only with a domain) plus the internal route <name>.internal for the test runner."""
        # App containers share a network with Traefik: only core may use the internal route.
        # internal_only=[] means: no internal route at all (dashboard).
        if internal_only != []:
            self._route(f"{name}-internal", f"{name}.internal", url, "internal", None, domain,
                        internal_only or own_addresses())
        if not domain:
            self.remove(name, internal=False)
        elif tls == "off":
            self._route(name, host, url, "web", None, domain, lan)
        else:
            self._route(name, host, url, "websecure", tls, domain, lan)

    def remove(self, name: str, internal: bool = True):
        (self.routes / f"{name}.yml").unlink(missing_ok=True)
        if internal:
            (self.routes / f"{name}-internal.yml").unlink(missing_ok=True)
