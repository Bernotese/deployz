import base64
import os
import re
import subprocess
from pathlib import Path

from .config import PROD_BRANCH
from .errors import DeployzError

SHA = re.compile(r"^[0-9a-f]{40}$")
FINAL_TAG = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
VERSION_TAG = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-rc\.(\d+))?$")


class Git:
    def __init__(self, credentials: list[tuple[str, str, str | None]], allow_local: bool):
        """credentials: (base URL, token, internal address or None) per Git platform."""
        self.credentials, self.allow_local = credentials, allow_local

    def check_url(self, url: str):
        allowed = url.startswith("https://") or (self.allow_local and url.startswith(("file://", "http://")))
        if not allowed:
            raise DeployzError(f"Repo-URL '{url}' ist nicht erlaubt.", "Eine https://-URL verwenden.")

    def _env(self) -> dict:
        protocols = "https:http:file" if self.allow_local else "https"
        config = []
        # Via environment, not arguments (would show in the process list); each token goes to its own platform only.
        for url, token, internal in self.credentials:
            basic = base64.b64encode(f"oauth2:{token}".encode()).decode()
            target = (internal or url).rstrip("/")
            config.append((f"http.{target}/.extraHeader", f"Authorization: Basic {basic}"))
            if internal:  # directly inside the Docker network, bypassing proxy and certificate
                config.append((f"url.{target}/.insteadOf", f"{url.rstrip('/')}/"))
                protocols = "https:http:file" if self.allow_local else "https:http"
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL=protocols,
                   GIT_CONFIG_COUNT=str(len(config)))
        for index, (key, value) in enumerate(config):
            env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"] = key, value
        return env

    def _run(self, *args: str, cwd: Path | None = None) -> str:
        try:
            done = subprocess.run(["git", *args], cwd=cwd, env=self._env(), capture_output=True,
                                  text=True, timeout=300)
        except subprocess.TimeoutExpired as error:
            raise DeployzError("Git-Aufruf hat zu lange gedauert.", status=502) from error
        if done.returncode:
            raise DeployzError(f"Git-Fehler: {done.stderr.strip()[-500:]}",
                               "Repo-URL, Ref und Git-Token prüfen.", 502)
        return done.stdout

    def refs(self, url: str) -> dict[str, str]:
        """All branches and tags with their commit."""
        rows = (line.split("\t") for line in self._run("ls-remote", "--heads", "--tags", url).splitlines())
        return {ref: sha for sha, ref in rows}

    def resolve(self, url: str, ref: str) -> str:
        """Resolve a tag, branch or full SHA to a commit SHA."""
        self.check_url(url)
        if SHA.match(ref):
            return ref
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$", ref):
            raise DeployzError(f"Ungültiger Ref '{ref}'.")
        found = {}
        for line in self._run("ls-remote", "--", url).splitlines():
            sha, name = line.split("\t", 1)
            found[name] = sha
        # Annotated tags: "^{}" points to the commit.
        for name in (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"):
            if name in found:
                return found[name]
        raise DeployzError(f"Ref '{ref}' nicht gefunden.", "Tag oder Branch zuerst pushen.", 404)

    def tags(self, url: str) -> list[str]:
        """Version tags (vX.Y.Z and vX.Y.Z-rc.N) in ascending order."""
        self.check_url(url)
        found = []
        for line in self._run("ls-remote", "--tags", "--refs", "--", url).splitlines():
            name = line.split("refs/tags/", 1)[1]
            match = VERSION_TAG.match(name)
            if match:  # an rc comes before the final version
                *version, rc = match.groups()
                found.append(((*map(int, version), int(rc) if rc else float("inf")), name))
        return [name for _, name in sorted(found)]

    def prod_obstacle(self, checkout: Path, ref: str, sha: str) -> str | None:
        """Why this release must not reach PROD; None if it is a final tag on the production branch."""
        if not FINAL_TAG.match(ref):
            return f"'{ref}' ist kein finaler Versions-Tag (vX.Y.Z)."
        try:
            tagged = self._run("rev-parse", "--verify", "--quiet", f"refs/tags/{ref}^{{commit}}", cwd=checkout)
        except DeployzError:
            return f"'{ref}' ist kein Git-Tag."
        if tagged.strip() != sha:
            return f"Der Tag {ref} zeigt auf einen anderen Commit."
        try:
            self._run("merge-base", "--is-ancestor", sha, f"refs/remotes/origin/{PROD_BRANCH}", cwd=checkout)
        except DeployzError:
            return f"Der Commit von {ref} liegt nicht auf {PROD_BRANCH}."
        return None

    def changes(self, checkout: Path, since: str | None) -> str:
        """Commit subjects since the version in PROD (otherwise only the latest)."""
        span = [f"{since}..HEAD"] if since else ["-1"]
        try:
            out = self._run("log", "-20", "--format=%s", *span, cwd=checkout)
        except DeployzError:  # the old version is no longer in the history
            out = self._run("log", "-1", "--format=%s", cwd=checkout)
        return out.strip()[:2000]

    def checkout(self, url: str, sha: str, target: Path):
        self.check_url(url)
        self._run("clone", "--quiet", "--no-checkout", "--", url, str(target))
        self._run("checkout", "--quiet", "--detach", sha, cwd=target)
