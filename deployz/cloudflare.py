import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

from .errors import DeployzError

API = "https://api.cloudflare.com/client/v4"


class Cloudflare:
    def __init__(self, token: str, api: str = API):
        self.token, self.api = token, api

    def _call(self, method: str, path: str, body: dict | None = None, **query):
        url = f"{self.api}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        request = urllib.request.Request(
            url, method=method, data=json.dumps(body).encode() if body else None,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)["result"]
        except urllib.error.HTTPError as error:
            raise DeployzError(f"Cloudflare antwortet mit {error.code}.",
                               "Token braucht Zone:DNS:Edit und Zone:Zone:Read für deine Zone.", 502) from error
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise DeployzError(f"Cloudflare nicht erreichbar: {error}", status=502) from error

    def zone(self, domain: str) -> str:
        labels = domain.split(".")
        for start in range(len(labels) - 1):
            found = self._call("GET", "/zones", name=".".join(labels[start:]))
            if found:
                return found[0]["id"]
        raise DeployzError(f"Das Token sieht keine Zone für '{domain}'.", "Zone und Token-Rechte prüfen.")

    def records(self, zone: str, name: str) -> list[dict]:
        return self._call("GET", f"/zones/{zone}/dns_records", name=name)

    def ensure_wildcard(self, domain: str, ip: str) -> str:
        """Creates *.domain but never changes an existing record."""
        zone, name = self.zone(domain), f"*.{domain}"
        existing = self.records(zone, name)
        if existing:
            have = ", ".join(f"{r['type']} {r['content']}" for r in existing)
            return f"{name} existiert bereits ({have}), unverändert gelassen."
        self._call("POST", f"/zones/{zone}/dns_records",
                   {"type": "A", "name": name, "content": ip, "proxied": False, "ttl": 300})
        return f"{name} → {ip} angelegt."

    def name_taken(self, fqdn: str) -> bool:
        return bool(self.records(self.zone(fqdn.split(".", 1)[1]), fqdn))
