import re

from test_prod import commit, run

from deployz.web import TABS, pipeline, set_password

PASSWORD = "ein-langes-passwort"


def login(client, service):
    set_password(service, PASSWORD)
    client.headers.pop("Authorization")
    assert client.post("/login", data={"password": PASSWORD}, follow_redirects=False).status_code == 303
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/").text).group(1)


def test_needs_login_and_limits_attempts(client, service):
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    set_password(service, PASSWORD)
    codes = [client.post("/login", data={"password": "falsch"}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_everything_works_without_an_agent(client, service, repo):
    csrf = login(client, service)

    def do(action, **fields):
        response = client.post("/ui/action", data={"csrf": csrf, "action": action, **fields}, follow_redirects=False)
        assert response.status_code in (200, 303), response.text
        assert "?e=" not in response.headers.get("location", ""), response.headers["location"]
        run(service)
        return response

    do("register", name="demo", repo_url=repo.as_uri())
    do("release", app="demo", ref="v1.0.0")
    do("promote", app="demo", release="1", force="1")
    commit(repo, "v2.0.0")
    do("release", app="demo", ref="v2.0.0")
    do("promote", app="demo", release="2", force="1")
    do("rollback", app="demo", env="prod")
    for action in ("stop", "start", "restart", "backup"):
        do(action, app="demo", env="dev")
    do("secret", app="demo", env="dev", name="DEMO_BUGS", value="<geheim>")
    service.add_finding("demo", 1, "dev", "test", {"title": "<script>x</script>", "severity": "low",
                                                  "location": "/", "steps": "s", "evidence": "e"})
    do("triage", app="demo", finding="1", status="ignored")
    do("settings", app="demo", promotion="approval")
    tabs = [f"/ui/apps/demo?tab={tab}" for tab in TABS]
    for url in ("/", "/ui/apps/demo", *tabs, "/ui/apps/demo/logs/dev", "/ui/jobs/1", "/ui/activity", "/ui/system"):
        page = client.get(url)
        assert page.status_code == 200, url
        assert "<script>x" not in page.text and "<geheim>" not in page.text
    token = re.search(r"dz_[\w-]+", do("token", name="agent", role="read").text).group(0)
    assert client.get("/api/v1/apps", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    do("delete_token", name="agent")
    do("remove", app="demo", confirm="demo")
    assert service.db.all("SELECT * FROM app") == []


def test_actions_return_to_their_tab(client, service, repo):
    csrf = login(client, service)

    def location(**fields):
        return client.post("/ui/action", data={"csrf": csrf, **fields}, follow_redirects=False).headers["location"]

    location(action="register", name="demo", repo_url=repo.as_uri())
    ok = location(action="settings", app="demo", promotion="approval", tab="settings")
    assert ok.startswith("/ui/apps/demo?m=") and ok.endswith("&tab=settings")
    bad = location(action="remove", app="demo", confirm="falsch", tab="settings")
    assert bad.startswith("/ui/apps/demo?e=") and bad.endswith("&tab=settings")
    assert "tab=" not in location(action="settings", app="demo", promotion="auto", tab="x&e=y")
    assert "Einstellungen gespeichert." in client.get(ok).text


def test_pipeline_shows_where_a_release_stands():
    def states(status, **last):
        return [step["state"] for step in pipeline({"status": status}, last)]

    passed, found = {"status": "succeeded", "passed": 1}, {"status": "succeeded", "passed": 0}
    assert states("building") == ["run", "wait", "wait", "wait"]
    assert states("failed", release={"status": "failed", "built": 0}) == ["fail", "wait", "wait", "wait"]
    assert states("failed", release={"status": "failed", "built": 1}) == ["done", "fail", "wait", "wait"]
    assert states("blocked", test=found) == ["done", "done", "fail", "wait"]
    assert states("live", test=passed, promote={"status": "succeeded"}) == ["done"] * 4
    assert states("live", promote={"status": "succeeded"}) == ["done", "done", "skip", "done"]


def test_forms_need_the_csrf_token(client, service, repo):
    login(client, service)
    response = client.post("/ui/action", data={"action": "register", "name": "x", "repo_url": repo.as_uri(),
                                              "csrf": "geraten"})
    assert response.status_code == 403 and service.db.all("SELECT * FROM app") == []


def test_dashboard_session_is_not_an_api_login(client, service):
    login(client, service)
    assert client.get("/api/v1/apps").status_code == 401
