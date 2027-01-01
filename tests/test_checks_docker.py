"""The app's own tests in a real container: no network, stops on timeout, leaves nothing behind."""
import shutil
import subprocess

import pytest

from deployz.docker import Docker
from deployz.errors import DeployzError
from deployz.spec import Checks, Resources

pytestmark = [pytest.mark.docker, pytest.mark.skipif(not shutil.which("docker"), reason="kein Docker")]
IMAGE = "deployz/check-probe:1"


def test_checks(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM alpine:3.21 AS test\nRUN touch /only-in-test\nFROM alpine:3.21\n")
    docker = Docker(tmp_path)
    docker.build(tmp_path, IMAGE)
    try:
        assert "gut" in docker.check(tmp_path, IMAGE, Checks(run="ls /only-in-test && echo gut", target="test"),
                                     Resources())
        for command in ("ls /only-in-test", "echo kaputt; exit 3", "wget -T 3 -q -O- http://1.1.1.1"):
            with pytest.raises(DeployzError, match="Tests der App fehlgeschlagen"):
                docker.check(tmp_path, IMAGE, Checks(run=command), Resources())
        slow = Checks(run="sleep 60")
        slow.timeout = 2
        with pytest.raises(DeployzError, match="zu lange"):
            docker.check(tmp_path, IMAGE, slow, Resources())
        left = subprocess.run(["docker", "ps", "-aq", "--filter", "name=dz-check-"], capture_output=True, text=True)
        assert left.stdout == "" and not docker.image_exists(f"{IMAGE}-checks")
    finally:
        docker.remove_image(IMAGE)
