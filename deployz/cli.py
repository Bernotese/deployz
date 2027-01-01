import argparse
import getpass
import os
import sys
import time
from pathlib import Path

import uvicorn

from . import auth
from .api import create_app
from .errors import DeployzError
from .service import SYSTEM, Service
from .web import set_password
from .tester import runner_from_env


def _service() -> Service:
    traefik = os.getenv("DEPLOYZ_TRAEFIK_DIR")
    return Service(Path(os.getenv("DEPLOYZ_DATA", "/var/lib/deployz")),
                   allow_local_repos=os.getenv("DEPLOYZ_ALLOW_LOCAL_REPOS") == "1",
                   traefik_dir=Path(traefik) if traefik else None, runner=runner_from_env())


def _ask(value, prompt, secret=False, interactive=True):
    if value is not None or not interactive:
        return value
    return (getpass.getpass if secret else input)(prompt).strip() or None


def _wait_certificate(service: Service, seconds: int = 240) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if service.certificate_status()["certificates"]:
            return True
        time.sleep(3)
    return False


def setup(service: Service, args):
    """First setup, can be repeated at any time. Empty input keeps the current value."""
    ask = sys.stdin.isatty()
    current = service.db.setting
    domain = _ask(args.domain,
                  f"Basisdomain, z. B. example.com [{current('base_domain', 'ohne Domain, nur Ports')}]: ",
                  interactive=ask)
    email = token = ip = None
    if domain or current("base_domain"):
        email = _ask(args.email, f"E-Mail für Let's Encrypt [{current('acme_email', '')}]: ", interactive=ask)
        token = _ask(os.getenv("DEPLOYZ_CLOUDFLARE_TOKEN"),
                     "Cloudflare-API-Token (Zone DNS Edit + Zone Read): ", True, ask)
        ip = _ask(args.ip, "IP dieses Servers für den Wildcard-DNS-Eintrag (leer = nicht anlegen): ",
                  interactive=ask)
    lan = _ask(args.lan, "Netze mit Zugriff auf DEV und Dashboard, mit Komma [10.x und 192.168.x]: ",
               interactive=ask)
    gitlab = _ask(args.gitlab_url, f"GitLab-URL [{current('gitlab_url', 'später')}]: ", interactive=ask)
    gitlab_token = _ask(os.getenv("DEPLOYZ_GITLAB_TOKEN"), "GitLab-Token (Scope api): ", True, ask)
    bundled = bool(current("forgejo_internal")) or args.forgejo
    forgejo = forgejo_token = None
    if not bundled and ask and not args.forgejo_url and not current("forgejo_url") and (domain or current("base_domain")):
        bundled = input("Eigenen Git-Server (Forgejo) mitinstallieren? [J/n]: ").strip().lower() in ("", "j", "ja", "y")
    if not bundled:
        forgejo = _ask(args.forgejo_url, f"Anderes Forgejo, URL [{current('forgejo_url', 'keins')}]: ", interactive=ask)
        if forgejo or current("forgejo_url"):
            forgejo_token = _ask(os.getenv("DEPLOYZ_FORGEJO_TOKEN"),
                                 "Forgejo-Token (repository und issue, lesen und schreiben): ", True, ask)

    domain_now = domain or current("base_domain")
    cf_token = token or service.sealed_setting("cloudflare_token")
    tls = args.tls or ("production" if current("tls") == "production" else
                       "staging" if domain_now and cf_token else "off")
    if tls != "off" and not (domain_now and cf_token):
        raise DeployzError("TLS braucht Domain und Cloudflare-Token.")
    service.configure(base_domain=domain, tls=tls, acme_email=email, cloudflare_token=token,
                      lan_ranges=[c.strip() for c in lan.split(",")] if lan else None,
                      gitlab_url=gitlab, gitlab_token=gitlab_token,
                      forgejo_url=forgejo, forgejo_token=forgejo_token)
    if ip:
        service.db.set_setting("server_ip", ip)
    if ip and service.cloudflare():
        print(service.cloudflare().ensure_wildcard(domain_now, ip))
    if tls == "staging" and not args.tls:
        print("Hole Testzertifikat (Let's Encrypt Staging), das dauert bis zu 4 Minuten ...")
        if not _wait_certificate(service):
            raise DeployzError("Kein Testzertifikat erhalten.",
                               "Prüfe: docker compose logs traefik. Danach setup erneut ausführen.")
        print("Testzertifikat erhalten. Hole das echte Zertifikat ...")
        service.configure(tls="production")
        if not _wait_certificate(service):
            raise DeployzError("Kein echtes Zertifikat erhalten.", "Prüfe: docker compose logs traefik.")
        print("Zertifikat ausgestellt.")
    elif not domain_now:
        print("Ohne Domain: Apps sind über feste Ports erreichbar, ohne HTTPS.")
    password = _ask(os.getenv("DEPLOYZ_ADMIN_PASSWORD"),
                    "Dashboard-Passwort (mind. 10 Zeichen, leer = unverändert): ", True, ask)
    if password:
        set_password(service, password)
    if bundled:
        try:
            forgejo_setup(service)
        except DeployzError as error:  # the rest of the setup still counts
            print(f"Forgejo ist noch nicht eingerichtet: {error.message} {error.hint}\n"
                  "Danach nachholen mit: deployz forgejo")
    if not service.db.one("SELECT 1 FROM token WHERE name='admin'"):
        print("Admin-Token (wird nur jetzt angezeigt):")
        print(auth.create_token(service.db, "admin", "admin"))
    else:
        print("Einstellungen gespeichert. Das Admin-Token existiert bereits.")


def forgejo_setup(service: Service, update: bool = False):
    print("Richte Forgejo ein, der erste Start lädt das Image ...", flush=True)
    done = service.setup_forgejo(update)
    print(f"Forgejo läuft: {done['url']}, Organisation '{done['organization']}'.")
    if done["password"]:
        print(f"Anmelden als {done['user']} (Passwort wird nur jetzt angezeigt, beim ersten Anmelden ändern):")
        print(done["password"])
    waiting = service.apps_elsewhere()
    if waiting:
        print(f"Noch nicht in Forgejo: {', '.join(waiting)}. Umziehen mit: deployz repo --all")


def move_repos(service: Service, apps: list[str]):
    failed = False
    for app in apps:
        try:
            done = service.setup_repo(SYSTEM, app)
            what = "Umgezogen" if done["moved"] else "Angelegt" if done["created"] else "Übernommen"
            print(f"{what}: {done['repo_url']}\n  Für Agents (Passwort = deployz-Token): {done['clone_url']}")
        except DeployzError as error:  # one app must not hold up the others
            failed = True
            print(f"{app}: {error.message} {error.hint}", file=sys.stderr)
    if failed:
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(prog="deployz")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="API und Worker starten")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    setup_cmd = commands.add_parser("setup", help="Setup (Domain, Zertifikat, Git-Plattform)")
    for flag in ("--gitlab-url", "--forgejo-url", "--domain", "--email", "--ip", "--lan"):
        setup_cmd.add_argument(flag)
    setup_cmd.add_argument("--forgejo", action="store_true", help="Mitgelieferten Git-Server ohne Rückfrage einrichten")
    setup_cmd.add_argument("--tls", choices=["off", "staging", "production"],
                           help="Ohne Angabe: erst staging prüfen, dann production")
    commands.add_parser("password", help="Dashboard-Passwort setzen")
    git = commands.add_parser("forgejo", help="Mitgelieferten Git-Server einrichten oder aktualisieren")
    git.add_argument("--backup", action="store_true", help="Sofort ein Backup anlegen")
    git.add_argument("--restore", metavar="ARCHIV", help="Stand aus einem Backup zurückholen")
    repo = commands.add_parser("repo", help="App-Repo in Forgejo anlegen oder von GitLab dorthin umziehen")
    repo.add_argument("app", nargs="?")
    repo.add_argument("--all", action="store_true", help="Alle Apps, die noch woanders liegen")
    token = commands.add_parser("token", help="Weiteres API-Token anlegen")
    token.add_argument("name")
    token.add_argument("--role", choices=auth.ROLES, default="deploy-dev")
    token.add_argument("--app")
    args = parser.parse_args()
    try:
        service = _service()
        if args.command == "serve":
            service.egress.serve()
            uvicorn.run(create_app(service), host=args.host, port=args.port)
        elif args.command == "setup":
            setup(service, args)
        elif args.command == "forgejo" and args.backup:
            print(f"Backup angelegt: _forgejo/{service.backup_forgejo()} (auf der VM im Backup-Ordner, "
                  "Standard: /var/backups/deployz)")
        elif args.command == "forgejo" and args.restore:
            kept = service.restore_forgejo(args.restore)
            print(f"Wiederhergestellt aus {args.restore}." + (f" Vorheriger Stand: {kept}" if kept else ""))
        elif args.command == "forgejo":
            forgejo_setup(service, update=True)
        elif args.command == "repo":
            if bool(args.app) == args.all:
                raise DeployzError("Entweder einen App-Namen oder --all angeben.")
            move_repos(service, service.apps_elsewhere() if args.all else [args.app])
        elif args.command == "password":
            set_password(service, os.getenv("DEPLOYZ_ADMIN_PASSWORD") or getpass.getpass("Neues Passwort: "))
            print("Passwort gespeichert.")
        else:
            print(auth.create_token(service.db, args.name, args.role, args.app))
    except DeployzError as error:
        sys.exit(f"{error.message} {error.hint}".strip())


if __name__ == "__main__":
    main()
