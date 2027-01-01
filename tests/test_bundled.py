"""Bundled Forgejo: rules without Docker. The real flow is in acceptance_forgejo.sh."""
import json

import pytest

from deployz import cli
from deployz.errors import DeployzError
from deployz.service import SYSTEM


class Taken:
    def name_taken(self, host):
        return host == "git.apps.test"


def test_preconditions_are_checked_before_anything_starts(service):
    with pytest.raises(DeployzError, match="Basisdomain"):
        service.setup_forgejo()
    service.configure(base_domain="apps.test", forgejo_url="https://git.example.com", forgejo_token="t")
    with pytest.raises(DeployzError, match="anderes Forgejo"):
        service.setup_forgejo()
    service.db.set_setting("forgejo_url", None)
    service.cloudflare = lambda: Taken()
    with pytest.raises(DeployzError, match="DNS-Eintrag"):
        service.setup_forgejo()
    assert not service.docker.git_file.exists()


def test_failed_forgejo_does_not_break_the_setup(service, capsys, monkeypatch):
    def broken(update=False):
        raise DeployzError("Image nicht ladbar.")

    service.setup_forgejo = broken
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    monkeypatch.setattr("sys.argv", ["deployz", "setup", "--domain", "apps.test", "--tls", "off", "--forgejo"])
    monkeypatch.setattr(cli, "_service", lambda: service)
    cli.main()
    out = capsys.readouterr().out
    assert "Image nicht ladbar" in out and out.strip().splitlines()[-1].startswith("dz_")


def test_restore_needs_an_existing_archive(service):
    with pytest.raises(DeployzError, match="gibt es nicht"):
        service.restore_forgejo("../../deployz.db")


def test_route_is_lan_only_and_disappears(service):
    service.configure(base_domain="apps.test", lan_ranges=["10.0.0.0/8"], forgejo_url="https://git.apps.test",
                      forgejo_token="t")
    file = service.traefik.routes / "git.yml"
    assert not file.exists()  # external Forgejo: not our proxy
    service.db.set_setting("forgejo_internal", service.forgejo_address)
    service.apply_proxy()
    http = json.loads(file.read_text())["http"]
    assert http["middlewares"]["git-lan"]["ipAllowList"]["sourceRange"] == ["10.0.0.0/8"]
    assert not (service.traefik.routes / "git-internal.yml").exists()
    service.db.set_setting("forgejo_internal", None)
    service.apply_proxy()
    assert not file.exists()


def test_git_is_reserved(service):
    with pytest.raises(DeployzError, match="Ungültiger App-Name"):
        service.register_app(SYSTEM, "git", "https://x/y.git")


def test_daily_backup_runs_once_a_day_and_keeps_five(service):
    made = []
    service.docker.backup_forgejo = lambda target: (made.append(target), target.write_text("x"))
    service.daily_forgejo_backup()
    assert made == []
    service.db.set_setting("forgejo_internal", service.forgejo_address)
    service.daily_forgejo_backup()
    service.daily_forgejo_backup()
    assert len(made) == 1
    root = made[0].parent
    for day in range(10, 17):
        (root / f"202601{day}T000000Z.tar.gz").write_text("alt")
    service.backup_forgejo()
    assert len(list(root.iterdir())) == 5 and made[-1].exists()
    service.docker.backup_forgejo = lambda target: 1 / 0
    service.db.set_setting("daily:_forgejo", None)
    service.daily_forgejo_backup()
    assert service.db.one("SELECT action FROM event ORDER BY id DESC")["action"] == "backup_failed"


def test_old_backups_move_and_nothing_is_lost(service, tmp_path, monkeypatch):
    service.backup_dir = tmp_path / "vm"
    old = service.data_dir / "backups"
    for name in ("_forgejo/1.tar.gz", "demo/prod/2026/web0.tar.gz"):
        (old / name).parent.mkdir(parents=True, exist_ok=True)
        (old / name).write_text(name)
    with monkeypatch.context() as patch:
        patch.setattr("shutil.copy2", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            service.move_old_backups()
    assert (old / "_forgejo/1.tar.gz").exists()
    service.move_old_backups()
    service.move_old_backups()
    assert not old.exists()
    for name in ("_forgejo/1.tar.gz", "demo/prod/2026/web0.tar.gz"):
        assert (service.backup_dir / name).read_text() == name
    service.backup_dir = old  # without a separate folder nothing may be touched
    old.mkdir()
    service.move_old_backups()
    assert old.exists()
