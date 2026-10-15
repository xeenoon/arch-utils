#!/usr/bin/env python3
# Forgejo push-webhook listener.
#
# Forgejo POSTs here whenever a push lands on a repo's `main` (which is what a
# PR merge is, under the hood). For each event we fast-forward the matching
# local clone under REPOS_DIR -- but only if it's sitting on a clean `main`
# with no local commits of its own, so this can never clobber someone's work.
#
#   WEBHOOK_SECRET=... FORGE_TOKEN=... ./webhook-listener.py
#
import hashlib
import hmac
import http.server
import json
import os
import subprocess
import sys

SECRET = os.environ["WEBHOOK_SECRET"].encode()
FORGE_TOKEN = os.environ["FORGE_TOKEN"]
REPOS_DIR = os.environ.get("REPOS_DIR", os.path.expanduser("~/repos"))
FORGE_HOST_URL = os.environ.get("FORGE_HOST_URL", "http://localhost:3000")
LISTEN_PORT = int(os.environ.get("WEBHOOK_PORT", "9001"))
FORGE_HOSTPORT = FORGE_HOST_URL.split("://", 1)[1]


def log(msg):
    print(msg, flush=True)


def verify(body, sig_header):
    if not sig_header:
        return False
    mac = hmac.new(SECRET, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, sig_header)


def sync_repo(owner, repo):
    local = os.path.join(REPOS_DIR, repo)
    if not os.path.isdir(os.path.join(local, ".git")):
        log(f"[skip] {repo}: no local clone at {local}")
        return

    branch = subprocess.run(
        ["git", "-C", local, "symbolic-ref", "--quiet", "--short", "HEAD"],
        capture_output=True, text=True,
    ).stdout.strip()
    if branch != "main":
        log(f"[skip] {repo}: local HEAD is on '{branch or 'detached'}', not main")
        return

    dirty = subprocess.run(
        ["git", "-C", local, "status", "--porcelain"],
        capture_output=True, text=True,
    ).stdout
    if dirty.strip():
        log(f"[skip] {repo}: working tree is dirty")
        return

    fetch_url = f"http://{owner}:{FORGE_TOKEN}@{FORGE_HOSTPORT}/{owner}/{repo}.git"
    fetch = subprocess.run(
        ["git", "-C", local, "fetch", fetch_url, "main:refs/remotes/origin/main"],
        capture_output=True, text=True,
    )
    if fetch.returncode != 0:
        log(f"[error] {repo}: fetch failed: {fetch.stderr.strip()}")
        return

    merge = subprocess.run(
        ["git", "-C", local, "merge", "--ff-only", "origin/main"],
        capture_output=True, text=True,
    )
    if merge.returncode == 0:
        log(f"[synced] {repo}: {merge.stdout.strip()}")
    else:
        log(f"[skip] {repo}: not a fast-forward ({merge.stderr.strip()})")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        sig = (
            self.headers.get("X-Forgejo-Signature")
            or self.headers.get("X-Gitea-Signature")
            or self.headers.get("X-Hub-Signature-256", "").removeprefix("sha256=")
        )
        if not verify(body, sig):
            self.send_response(401)
            self.end_headers()
            return

        self.send_response(204)
        self.end_headers()

        event = self.headers.get("X-Forgejo-Event") or self.headers.get("X-Gitea-Event")
        if event != "push":
            return
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return
        if payload.get("ref") != "refs/heads/main":
            return
        full_name = payload.get("repository", {}).get("full_name", "")
        if "/" not in full_name:
            return
        owner, repo = full_name.split("/", 1)
        sync_repo(owner, repo)


def main():
    server = http.server.ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler)
    log(f"webhook listener on :{LISTEN_PORT}, syncing repos under {REPOS_DIR}")
    server.serve_forever()


if __name__ == "__main__":
    main()
