"""Read-only Docker Hub network diagnostics. Never prints credentials or tokens."""
import json
import os
from pathlib import Path
import socket
from urllib.parse import urlsplit
from urllib.request import getproxies

import httpx


def endpoint(value):
    if isinstance(value, dict):
        value = value.get("value", "")
    if not value:
        return None
    if value in ("system", "manual", "none", "noProxy", "same-as-host"):
        return value
    parsed = urlsplit(value if "://" in str(value) else "http://" + str(value))
    try:
        return {"scheme": parsed.scheme, "host": parsed.hostname, "port": parsed.port}
    except ValueError:
        return "configured"


def output(name, value):
    print(json.dumps({name: value}, ensure_ascii=False), flush=True)


def main():
    domains = ["auth.docker.io", "registry-1.docker.io"]
    for domain in domains:
        try:
            output("system_dns", {"domain": domain, "addresses": sorted({a[4][0] for a in socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)})})
        except OSError as exc:
            output("system_dns", {"domain": domain, "error_type": type(exc).__name__})
    output("system_proxy_endpoints", {k: endpoint(v) for k, v in getproxies().items() if k != "no"})
    settings = Path(os.environ["APPDATA"]) / "Docker" / "settings-store.json"
    if settings.exists():
        data = json.loads(settings.read_text(encoding="utf-8-sig"))
        output("docker_proxy_keys", [k for k in data if "proxy" in k.lower()])
        for key, value in data.items():
            if key.lower() in ("proxyhttpmode", "overrideproxyhttp", "overrideproxyhttps"):
                output("docker_proxy_setting", {"key": key, "endpoint": endpoint(value)})
    for domain in domains:
        try:
            with httpx.Client(timeout=12, follow_redirects=False) as client:
                response = client.get("https://dns.google/resolve", params={"name": domain, "type": "A"})
                data = response.json()
                output("https_dns", {"domain": domain, "http_status": response.status_code,
                                     "addresses": [a["data"] for a in data.get("Answer", []) if a.get("type") == 1]})
        except (httpx.HTTPError, ValueError) as exc:
            output("https_dns", {"domain": domain, "error_type": type(exc).__name__})
    for trust_env in (False, True):
        try:
            with httpx.Client(timeout=12, trust_env=trust_env, follow_redirects=False) as client:
                response = client.get("https://auth.docker.io/token", params={"service": "registry.docker.io", "scope": "repository:library/python:pull"})
                output("hub_auth", {"use_system_proxy": trust_env, "http_status": response.status_code,
                                    "token_returned": bool(response.is_success and response.json().get("token"))})
        except (httpx.HTTPError, ValueError) as exc:
            output("hub_auth", {"use_system_proxy": trust_env, "error_type": type(exc).__name__})


if __name__ == "__main__":
    main()
