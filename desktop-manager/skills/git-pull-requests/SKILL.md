# Git Pull Requests

Use this workflow in the `desktop-manager` sandbox clone when a task must end in a Forgejo pull request instead of a direct `main` update.

## Branching

1. Start from `main`.
2. Create a branch named `wip/<short-description>`.
3. Keep the branch focused on the task.

## Verification

1. Run a real verification command before opening the PR.
2. Capture the exact command text.
3. Capture the real output or result summary.
4. Put that proof in the PR body.

## Commit and push

1. Commit in clear logical steps.
2. Push with `git push -u origin wip/<short-description>`.
3. Never push commits directly to `main`.

## Opening the PR

Use the sandbox helper:

```bash
open-pr wip/<short-description> "Concise title" <<'BODY'
## Changes
- file: what changed and why
## Proof it works
- exact command  ->  actual output
BODY
```

## Updating an existing PR

1. Push more commits to the same `wip/*` branch.
2. Update the PR body through the Forgejo API if the proof or screenshots changed.

Example PATCH flow:

```bash
python3 - <<'PY'
import json, urllib.request

cfg = {}
for line in open('/workspace/.agent/config'):
    line = line.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    k, v = line.split('=', 1)
    cfg[k] = v.strip().strip('"')

url = f"{cfg['FORGE_URL']}/api/v1/repos/{cfg['FORGE_OWNER']}/{cfg['FORGE_REPO']}/pulls/1"
payload = json.dumps({"body": "new body text"}).encode()
req = urllib.request.Request(
    url,
    data=payload,
    method="PATCH",
    headers={
        "Authorization": f"token {cfg['FORGE_TOKEN']}",
        "Content-Type": "application/json",
    },
)
urllib.request.urlopen(req).read()
PY
```

## Uploading a screenshot attachment to Forgejo

Do not commit proof images if they are only PR evidence. Generate them into a temp directory such as `/tmp/brightness-popup-proof`, then upload them to the PR's issue record through the Forgejo API.

The endpoint that worked here was:

`POST /api/v1/repos/{owner}/{repo}/issues/{index}/assets?name=<filename>`

The multipart field name is `attachment`.

Example upload:

```bash
python3 - <<'PY'
import subprocess

cfg = {}
for line in open('/workspace/.agent/config'):
    line = line.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    k, v = line.split('=', 1)
    cfg[k] = v.strip().strip('"')

url = (
    f"{cfg['FORGE_URL']}/api/v1/repos/"
    f"{cfg['FORGE_OWNER']}/{cfg['FORGE_REPO']}/issues/1/assets"
    f"?name=brightness-before-vs-after.png"
)

print(subprocess.check_output([
    'curl', '-sS', '-X', 'POST',
    '-H', f"Authorization: token {cfg['FORGE_TOKEN']}",
    '-F', 'attachment=@/tmp/brightness-popup-proof/brightness-before-vs-after.png',
    url,
], text=True))
PY
```

Forgejo returns JSON with `browser_download_url`. Use that URL in the PR body:

```md
![Screenshot](http://localhost:3000/attachments/<uuid>)
```
