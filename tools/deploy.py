#!/usr/bin/env python3
"""(Re)starts the server container on the host named in config.local.yaml.

By default it runs the image that CI built and published for the current commit, which must be on
the main branch on GitHub; it waits for CI if the image isn't there yet. --commit picks another
commit, e.g. to go back. --build builds the working copy on the server instead, without CI.

Everything runs through `docker --host ssh://<server.ssh>`. The data directory (server.data_dir,
default ~/tylo-remote-data on the server) is created if needed and owned by the SSH user, who can
edit state.yaml directly.

Usage: tools/deploy.py [--config config.local.yaml] [--commit REV | --build]
       tools/deploy.py [--config config.local.yaml] <docker compose args...>   (e.g. ps, logs -f)
"""

import argparse
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))
WAIT_FOR_CI_S = 300

from tylo.config_tool import ConfigError, load_config, server_env  # noqa: E402


def ssh(target: str, command: str) -> str:
    return subprocess.run(["ssh", target, command], check=True, capture_output=True, text=True).stdout.strip()


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def is_published(repo: str, tag: str) -> bool:
    """Whether ghcr.io has this public image."""
    try:
        with urllib.request.urlopen(f"https://ghcr.io/token?scope=repository:{repo}:pull", timeout=10) as r:
            token = json.load(r)["token"]
        accept = "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, "
        accept += "application/vnd.docker.distribution.manifest.v2+json"
        headers = {"Authorization": f"Bearer {token}", "Accept": accept}
        req = urllib.request.Request(f"https://ghcr.io/v2/{repo}/manifests/{tag}", headers=headers, method="HEAD")
        with urllib.request.urlopen(req, timeout=10):
            return True
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            return False
        raise


def ci_image(rev: str | None) -> str:
    """The image CI published for a commit (default: the current one), waiting for it if needed."""
    if rev is None:
        # These end up in the image; deploying without them would be a surprise.
        dirty = git("status", "--porcelain", "--", "python/tylo", "python/tylo_server", "web", "Dockerfile", "pyproject.toml")
        if dirty:
            sys.exit(f"uncommitted changes:\n{dirty}\nCommit and push them, or use `make deploy-local`.")
    try:
        sha = git("rev-parse", "--verify", f"{rev or 'HEAD'}^{{commit}}")
    except subprocess.CalledProcessError:
        sys.exit(f"no such commit: {rev}")
    git("fetch", "--quiet", "origin", "main")
    if subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/main"], cwd=ROOT).returncode:
        sys.exit(f"{sha[:7]} is not on GitHub's main branch. Push it, or use `make deploy-local`.")
    m = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", git("remote", "get-url", "origin"))
    if not m:
        sys.exit("the origin remote is not on GitHub; use `make deploy-local`.")
    repo = m[1].lower()
    deadline = time.monotonic() + WAIT_FOR_CI_S
    waiting = False
    while not is_published(repo, sha):
        if time.monotonic() > deadline:
            sys.exit(f"no published image for {sha[:7]}: check the CI run on GitHub, or use `make deploy-local`.")
        if not waiting:
            print(f"waiting for CI to publish the image for {sha[:7]}...", flush=True)
            waiting = True
        time.sleep(5)
    return f"ghcr.io/{repo}:{sha}"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=str(ROOT / "config.local.yaml"))
    which = p.add_mutually_exclusive_group()
    which.add_argument("--commit", metavar="REV", help="run the image CI published for this commit")
    which.add_argument("--build", action="store_true", help="build the working copy on the server")
    args, compose_args = p.parse_known_args()
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        sys.exit(f"config problem: {e}")
    image = "tylo-remote:latest"  # What --build makes; other compose commands ignore it.
    if not compose_args:
        compose_args = ["up", "-d", "--build"]
        if not args.build:
            image = ci_image(args.commit)
            compose_args = ["up", "-d", "--no-build", "--pull", "always"]
            print(f"deploying {image}")
    target = cfg["server"]["ssh"]
    data_dir = cfg["server"].get("data_dir") or "~/tylo-remote-data"
    print(f"preparing {data_dir} on the server...")
    info = ssh(target, f"mkdir -p {data_dir} && chmod 700 {data_dir} && cd {data_dir} && pwd && id -u && id -g")
    abs_dir, uid, gid = info.splitlines()[-3:]

    env_file = ROOT / ".deploy.env"
    env = server_env(cfg)
    env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items() if k != "TYLO_PUBLISH"))
    env_file.chmod(0o600)
    try:
        compose_env = dict(
            os.environ,
            DOCKER_HOST=f"ssh://{target}",
            TYLO_PUBLISH=env["TYLO_PUBLISH"],
            TYLO_DATA_DIR=abs_dir,
            TYLO_UID=uid,
            TYLO_GID=gid,
            TYLO_IMAGE=image,
        )
        cmd = ["docker", "compose", "--project-name", "tylo-remote", *compose_args]
        print("+", shlex.join(cmd), f"(on {target})")
        subprocess.run(cmd, cwd=ROOT, env=compose_env, check=True)
    finally:
        env_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
