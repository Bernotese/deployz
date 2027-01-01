"""Installation settings from the environment (.env, see .env.example).

Everything personal (domain, tokens, networks) is entered in `deployz setup` and stored in the database.
"""
import os
import re
import sys


def _value(name: str, default: str, pattern: str) -> str:
    value = os.getenv(name) or default  # Compose passes unset variables as empty strings
    if not re.fullmatch(pattern, value):
        sys.exit(f"{name}: invalid value '{value}'")
    return value


def _ports(name: str, default: str) -> range:
    first, last = map(int, _value(name, default, r"\d{4,5}-\d{4,5}").split("-"))
    if not 1024 <= first < last <= 65535:
        sys.exit(f"{name}: invalid range '{first}-{last}'")
    return range(first, last + 1)


LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
DASHBOARD_HOST = _value("DEPLOYZ_DASHBOARD_HOST", "deployz", LABEL)  # <label>.<base domain>
GIT_HOST = _value("DEPLOYZ_GIT_HOST", "git", LABEL)
PROD_BRANCH = _value("DEPLOYZ_PROD_BRANCH", "main", r"[A-Za-z0-9][A-Za-z0-9._/-]*")
APP_PORTS = _ports("DEPLOYZ_APP_PORTS", "20000-20999")  # only used without a domain
DNS_DELAY = int(_value("DEPLOYZ_DNS_DELAY", "60", r"\d{1,4}"))  # seconds before the certificate challenge
RESERVED = {"deployz", "git", DASHBOARD_HOST, GIT_HOST}  # not available as app names

if DASHBOARD_HOST == GIT_HOST:
    sys.exit("DEPLOYZ_DASHBOARD_HOST and DEPLOYZ_GIT_HOST must differ")
