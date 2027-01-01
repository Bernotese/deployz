"""Reads and validates the deployz.yaml of an app repository."""
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .errors import DeployzError

NAME = r"^[a-z][a-z0-9-]{0,30}$"
ENV_NAME = r"^[A-Za-z_][A-Za-z0-9_]*$"
SEVERITIES = Literal["low", "medium", "high", "critical"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _container_path(path: str) -> str:
    if not path.startswith("/") or path == "/" or ":" in path or "$" in path:
        raise ValueError(f"'{path}' ist kein gültiger absoluter Pfad im Container")
    return path


def _env_names(names: list[str]) -> list[str]:
    import re
    for name in names:
        if not re.match(ENV_NAME, name):
            raise ValueError(f"'{name}' ist kein gültiger Variablenname")
    return names


class Web(Strict):
    build: str = "."
    port: int = Field(ge=1, le=65535)
    health: str | None = Field(None, pattern=r"^/[A-Za-z0-9_./?=&-]*$")

    @property
    def health_path(self) -> str:
        return self.health or "/"


class Service(Strict):
    image: str = Field(pattern=r"^[a-z0-9][A-Za-z0-9_./:@-]*$")
    volume: str | None = None
    env: list[str] = []

    _volume = field_validator("volume")(lambda cls, v: v if v is None else _container_path(v))
    _env = field_validator("env")(lambda cls, v: _env_names(v))


class Secret(Strict):
    """Created by deployz per environment. Random without value; value is a fixed, non-secret value."""

    value: str | None = Field(None, min_length=1, max_length=200)
    length: int = Field(32, ge=16, le=128)


class Checks(Strict):
    """The app's own tests before the rollout, in the built image: no network, volumes or secrets."""

    run: str = Field(min_length=1, max_length=1000)
    target: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")  # build stage with test tools
    timeout: int = Field(600, ge=10, le=3600)


class Test(Strict):
    login: list[str] = []  # names from "secrets": DEV values the test agent gets to sign in
    goals: list[str] = []
    block_on: SEVERITIES = "medium"


class Resources(Strict):
    memory: str = Field("512m", pattern=r"^\d+[kmg]$")
    cpus: float = Field(1, gt=0)


class Spec(Strict):
    name: str = Field(pattern=NAME)
    description: str | None = Field(None, max_length=200)
    icon: str | None = Field(None, pattern=r"^[a-z0-9][a-z0-9-]{0,40}$")
    web: Web
    services: dict[str, Service] = {}
    volumes: list[str] = []
    strategy: Literal["blue-green", "recreate"] = "blue-green"
    seed: str | None = None
    env: list[str] = []
    secrets: dict[str, Secret] = {}
    checks: Checks | None = None
    test: Test = Test()
    resources: Resources = Resources()

    _volumes = field_validator("volumes")(lambda cls, v: [_container_path(p) for p in v])
    _env = field_validator("env")(lambda cls, v: _env_names(v))

    @field_validator("secrets", mode="before")
    def _empty_rules(cls, secrets):  # "NAME:" without details means: random
        return {k: v or {} for k, v in secrets.items()} if isinstance(secrets, dict) else secrets

    @field_validator("secrets")
    def _secret_names(cls, secrets):
        _env_names(list(secrets))
        if "APP_VERSION" in secrets:
            raise ValueError("APP_VERSION setzt deployz selbst")
        return secrets

    @model_validator(mode="after")
    def _login_is_declared(self):
        missing = [n for n in self.test.login if n not in self.secrets]
        if missing:
            raise ValueError(f"test.login nennt Namen, die nicht unter secrets stehen: {', '.join(missing)}")
        return self

    @field_validator("services")
    def _service_names(cls, services):
        import re
        for name in services:
            if name == "web" or not re.match(NAME, name):
                raise ValueError(f"'{name}' ist kein gültiger Service-Name")
        return services


def inside(root: Path, relative: str) -> Path:
    """Resolves a path from the repository and prevents it from leading outside (also via symlink)."""
    root = root.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise DeployzError(f"Pfad '{relative}' führt aus dem Repository hinaus.")
    return target


def load(checkout: Path, app_path: str) -> tuple[Spec, Path]:
    """Returns the spec and the build directory."""
    base = inside(checkout, app_path)
    file = inside(checkout, f"{app_path}/deployz.yaml")
    if not file.is_file():
        raise DeployzError(f"Keine deployz.yaml in '{app_path}'.", "Datei anlegen oder 'path' der App anpassen.")
    try:
        spec = Spec.model_validate(yaml.safe_load(file.read_text()))
    except (yaml.YAMLError, ValidationError) as error:
        raise DeployzError(f"deployz.yaml ist ungültig: {error}") from error
    context = inside(checkout, str(base.relative_to(checkout.resolve()) / spec.web.build))
    if not (context / "Dockerfile").is_file():
        raise DeployzError(f"Kein Dockerfile in '{spec.web.build}'.")
    return spec, context
