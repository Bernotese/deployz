"""Git platforms that host app repositories: GitLab and Forgejo, also both at once."""
import base64
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

from .config import PROD_BRANCH
from .errors import DeployzError

STATUS_NAME = "deployz"
MAX_DIFF = 60_000


class Forge:
    kind = name = scope_hint = ""
    migration = ""  # name of this platform in Forgejo's migration API

    def __init__(self, url: str, token: str, internal: str | None = None):
        """internal: address in the Docker network if the platform runs next to deployz; url stays the public one."""
        self.url, self.token, self.internal = url.rstrip("/"), token, internal
        self.api = (internal or url).rstrip("/")

    def project(self, repo_url: str) -> str | None:
        """Project path if the repository lives on this platform."""
        if not repo_url.startswith(self.url + "/"):
            return None
        return repo_url[len(self.url) + 1:].removesuffix("/").removesuffix(".git")

    def _request(self, method: str, url: str, headers: dict, body: dict | None, raw: bool = False,
                 timeout: int = 30):
        request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                         headers={**headers, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read()
                return data.decode(errors="replace") if raw else json.loads(data or b"null")
        except urllib.error.HTTPError as error:
            raise DeployzError(f"{self.name} antwortet mit {error.code}.", self.scope_hint, 502) from error
        except (OSError, http.client.HTTPException, ValueError) as error:  # also an aborted response or HTML instead of JSON
            raise DeployzError(f"{self.name} nicht erreichbar: {error}", status=502) from error

    def _call(self, method: str, project: str, path: str, body: dict | None = None):
        raise NotImplementedError

    def compare_url(self, project: str, old: str, new: str) -> str:
        raise NotImplementedError

    def pulls(self, project: str) -> list[dict]:
        """Open pull requests from the same repository (no forks: foreign code): number, branch, sha."""
        raise NotImplementedError

    def set_status(self, project: str, sha: str, state: str, text: str, url: str | None):
        """state: pending, success or failure."""
        raise NotImplementedError

    def _only_forgejo(self, *_):
        raise DeployzError(f"Das geht nur mit Forgejo, diese App liegt auf {self.name}.",
                           "Siehe docs/FORGEJO.md.", 409)

    open_pulls = create_pull = show_pull = merge_pull = _only_forgejo

    def issue_title(self, project: str, number: int) -> str:
        return self._call("GET", project, f"/issues/{number}")["title"]


class GitLab(Forge):
    migration = "gitlab"
    kind, name, scope_hint = "gitlab", "GitLab", "Token braucht den Scope 'api'."

    def _call(self, method: str, project: str, path: str, body: dict | None = None):
        return self._request(method, f"{self.api}/api/v4/projects/{urllib.parse.quote(project, safe='')}{path}",
                             {"PRIVATE-TOKEN": self.token}, body)

    def compare_url(self, project: str, old: str, new: str) -> str:
        return f"{self.url}/{project}/-/compare/{old}...{new}"

    def create_issue(self, project: str, title: str, description: str) -> dict:
        issue = self._call("POST", project, "/issues",
                           {"title": title, "description": description, "labels": "deployz,bug"})
        return {"number": issue["iid"], "url": issue["web_url"]}

    def comment(self, project: str, number: int, text: str):
        self._call("POST", project, f"/issues/{number}/notes", {"body": text})

    def set_open(self, project: str, number: int, is_open: bool):
        self._call("PUT", project, f"/issues/{number}", {"state_event": "reopen" if is_open else "close"})

    def pulls(self, project: str) -> list[dict]:
        rows = self._call("GET", project, "/merge_requests?state=opened&per_page=50")
        return [{"number": r["iid"], "branch": r["source_branch"], "sha": r["sha"]} for r in rows
                if r["source_project_id"] == r["target_project_id"] and r["sha"]]

    def set_status(self, project: str, sha: str, state: str, text: str, url: str | None):
        self._call("POST", project, f"/statuses/{sha}", {
            "state": "failed" if state == "failure" else state, "name": STATUS_NAME, "description": text,
            **({"target_url": url} if url else {})})


class Forgejo(Forge):
    migration = "gitea"
    kind, name = "forgejo", "Forgejo"
    scope_hint = "Token braucht Schreibrecht für Issues und Repositories, der Benutzer Zugriff auf das Repo."

    def call(self, method: str, path: str, body: dict | None = None):
        return self._request(method, f"{self.api}/api/v1{path}", {"Authorization": f"token {self.token}"}, body)

    def delete_token(self, user: str, password: str, name: str):
        """Tokens can only be deleted with the password."""
        basic = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._request("DELETE", f"{self.api}/api/v1/users/{user}/tokens/{name}",
                      {"Authorization": f"Basic {basic}"}, None)

    def _call(self, method: str, project: str, path: str, body: dict | None = None):
        return self.call(method, f"/repos/{urllib.parse.quote(project)}{path}", body)

    def compare_url(self, project: str, old: str, new: str) -> str:
        return f"{self.url}/{project}/compare/{old}...{new}"

    def create_issue(self, project: str, title: str, description: str) -> dict:
        issue = self._call("POST", project, "/issues", {"title": title, "body": description})
        return {"number": issue["number"], "url": issue["html_url"]}

    def comment(self, project: str, number: int, text: str):
        self._call("POST", project, f"/issues/{number}/comments", {"body": text})

    def set_open(self, project: str, number: int, is_open: bool):
        self._call("PATCH", project, f"/issues/{number}", {"state": "open" if is_open else "closed"})

    def pulls(self, project: str) -> list[dict]:
        rows = self._call("GET", project, "/pulls?state=open&limit=50")
        return [{"number": r["number"], "branch": r["head"]["ref"], "sha": r["head"]["sha"]} for r in rows
                if r["head"]["repo_id"] == r["base"]["repo_id"]]

    def set_status(self, project: str, sha: str, state: str, text: str, url: str | None):
        self._call("POST", project, f"/statuses/{sha}", {
            "state": state, "context": STATUS_NAME, "description": text, "target_url": url or ""})

    def _pull(self, project: str, row: dict) -> dict:
        statuses = self._call("GET", project, f"/commits/{row['head']['sha']}/status").get("statuses") or []
        found = next((s for s in statuses if s["context"] == STATUS_NAME), None)
        return {"number": row["number"], "title": row["title"], "state": "merged" if row.get("merged") else row["state"],
                "branch": row["head"]["ref"], "sha": row["head"]["sha"], "url": row["html_url"],
                "check": {"state": found["status"], "text": found["description"]} if found else None}

    def open_pulls(self, project: str) -> list[dict]:
        return [self._pull(project, r) for r in self._call("GET", project, "/pulls?state=open&limit=50")]

    def create_pull(self, project: str, branch: str, title: str, text: str) -> dict:
        row = self._call("POST", project, "/pulls", {"head": branch, "base": PROD_BRANCH, "title": title, "body": text})
        return self._pull(project, row)

    def show_pull(self, project: str, number: int) -> dict:
        row = self._call("GET", project, f"/pulls/{number}")
        diff = self._request("GET", f"{self.api}/api/v1/repos/{urllib.parse.quote(project)}/pulls/{number}.diff",
                             {"Authorization": f"token {self.token}"}, None, raw=True)
        return {**self._pull(project, row), "description": row["body"], "conflicts": not row["mergeable"],
                "diff": diff[:MAX_DIFF], "diff_complete": len(diff) <= MAX_DIFF}

    def merge_pull(self, project: str, number: int, sha: str):
        self._call("POST", project, f"/pulls/{number}/merge",
                   {"Do": "merge", "head_commit_id": sha, "delete_branch_after_merge": True})

    def ensure_repo(self, org: str, name: str) -> bool:
        """Create the repository if missing and protect the production branch. True if it is new."""
        project, created = f"{org}/{name}", False
        if name not in self._repo_names(org):
            self.call("POST", f"/orgs/{org}/repos", {"name": name, "private": True, "auto_init": True,
                                                     "default_branch": PROD_BRANCH})
            created = True
        rule = {"enable_push": False, "enable_status_check": True, "status_check_contexts": [STATUS_NAME]}
        if PROD_BRANCH in [r["rule_name"] for r in self._call("GET", project, "/branch_protections")]:
            self._call("PATCH", project, f"/branch_protections/{PROD_BRANCH}", rule)
        else:
            self._call("POST", project, "/branch_protections", {**rule, "rule_name": PROD_BRANCH,
                                                                "branch_name": PROD_BRANCH})
        return created

    def migrate(self, source: Forge, repo_url: str, org: str, name: str):
        """Copy code, tags, issues and labels from another platform; nothing changes there."""
        try:
            self._request("POST", f"{self.api}/api/v1/repos/migrate", {"Authorization": f"token {self.token}"}, {
                "clone_addr": repo_url, "service": source.migration, "auth_token": source.token, "repo_owner": org,
                "repo_name": name, "private": True, "issues": True, "labels": True, "milestones": True}, timeout=1800)
        except DeployzError as error:
            raise DeployzError(f"Kopieren von {repo_url} nach Forgejo fehlgeschlagen: {error.message}",
                               f"Die App bleibt auf {source.name}. Erreicht der Server {source.url}, und darf das "
                               f"hinterlegte Token das Repo lesen? Details: docker logs deployz-forgejo", 502) from error

    def _repo_names(self, org: str) -> list[str]:
        names, page = [], 1
        while rows := self.call("GET", f"/orgs/{org}/repos?limit=50&page={page}"):
            names += [r["name"].lower() for r in rows]
            page += 1
        return names


FORGES = (GitLab, Forgejo)


def block(text: str) -> str:
    """Foreign text as a code block: neither quick actions nor mentions work inside."""
    return "~~~~\n" + text.replace("~~~~", "~ ~ ~ ~") + "\n~~~~"
