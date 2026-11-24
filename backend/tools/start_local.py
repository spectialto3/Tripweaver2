"""Start the Compose stack while redacting local credentials from diagnostics."""
from pathlib import Path
import os
import subprocess
import sys
from urllib.request import getproxies

from dotenv import dotenv_values


def docker_environment(parent=None, system_proxies=None):
    """Expose Windows' HTTP proxy to BuildKit's client-side auth helper.

    Docker's system proxy and the Docker CLI's Go HTTP client can use different
    proxy sources. Keep explicit terminal settings, then fall back to the OS.
    """
    env = dict(os.environ if parent is None else parent)
    proxies = getproxies() if system_proxies is None else system_proxies
    for scheme in ("http", "https"):
        name = scheme.upper() + "_PROXY"
        value = env.get(name) or env.get(name.lower()) or proxies.get(scheme)
        if value:
            env[name] = value
    return env


if __name__ == "__main__":
    # BuildKit/Vite logs contain Unicode even when Windows defaults to GBK.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(__file__).resolve().parents[2]
    values = dotenv_values(root / ".env")
    secrets = [v for k, v in values.items() if v and len(v) >= 6 and any(s in k for s in ("KEY", "PASSWORD", "SECURITY_JS_CODE"))]
    env = docker_environment()
    secrets.extend(v for k, v in env.items() if k.upper() in ("HTTP_PROXY", "HTTPS_PROXY") and v)
    process = subprocess.Popen(["docker", "compose", "up", "--build", "-d"], cwd=root,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace", env=env)
    for line in process.stdout:
        for secret in secrets:
            line = line.replace(secret, "<redacted>")
        print(line, end="", flush=True)
    sys.exit(process.wait())
