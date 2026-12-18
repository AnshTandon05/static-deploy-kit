#!/usr/bin/env python3
"""Deploy a folder of static files to a server over SFTP, safely.

For each file:
  1. hash it locally (SHA-256),
  2. if the server already has it, download the live copy into backups/<timestamp>/ first,
  3. upload to a temporary name, then rename over the live file (no half-written pages),
  4. read the file back from the server and check its SHA-256 matches. A mismatch stops the deploy.
Then purge exactly the URLs that changed from the Cloudflare cache (by URL, not "purge everything").

Nothing is ever deleted on the server: files you don't ship stay put.

  python deploy.py build/ --dry-run          # show what would change
  python deploy.py build/                    # deploy
  python deploy.py --rollback backups/20261124-153012   # put the backed-up files back

Settings come from .env (see .env.example). Requires: pip install -r requirements.txt
"""
import argparse
import hashlib
import json
import os
import posixpath
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


# ---- settings ----------------------------------------------------------------------------------------------
def load_env(path=HERE / ".env"):
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def setting(name, default=None, required=True):
    v = os.environ.get(name, default)
    if required and not v:
        sys.exit(f"Missing {name}. Copy .env.example to .env and fill it in.")
    return v


# ---- pure helpers (tested in tests/) -----------------------------------------------------------------------
def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def manifest(folder):
    """Every file under folder -> (posix relative path, sha256). Skips dotfiles except .htaccess."""
    folder = Path(folder)
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if p.is_file() and not any(part.startswith(".") and part != ".htaccess" for part in rel.split("/")):
            out.append((rel, sha256_bytes(p.read_bytes())))
    return out


def remote_path(remote_root, rel):
    """remote_root is the web root as the SFTP user sees it. On a chrooted account that is a
    chroot-relative path such as /public_html, not the absolute server path."""
    return posixpath.join(remote_root.rstrip("/") or "/", rel)


def urls_for(site_url, rel):
    """URLs to purge for one file. A page at a/b/index.html is served at /a/b/ and /a/b, so both are purged.
    Partials (header, footer, CSS, JS) are purged as their own URLs: purging the page does not purge them."""
    base = site_url.rstrip("/")
    if rel == "index.html":
        return [base + "/"]
    if rel.endswith("/index.html"):
        d = rel[: -len("index.html")]
        return [f"{base}/{d}", f"{base}/{d.rstrip('/')}"]
    if rel == ".htaccess" or rel.endswith("/.htaccess"):
        return []
    return [f"{base}/{rel}"]


def chunks(items, n=30):   # Cloudflare accepts up to 30 URLs per purge call on most plans
    return [items[i:i + n] for i in range(0, len(items), n)]


# ---- server ------------------------------------------------------------------------------------------------
def connect():
    import paramiko   # imported here so the helpers and tests don't need it
    host, port, user = setting("SFTP_HOST"), int(setting("SFTP_PORT", "22")), setting("SFTP_USER")
    key_file, password = os.environ.get("SFTP_KEY_FILE"), os.environ.get("SFTP_PASSWORD")
    key_file = os.path.expanduser(key_file) if key_file else None
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    known = os.environ.get("SFTP_KNOWN_HOSTS")
    if known:
        client.load_host_keys(known)
    client.set_missing_host_key_policy(paramiko.RejectPolicy())   # unknown host = stop; add it to known_hosts first
    client.connect(host, port=port, username=user, key_filename=key_file or None, password=password or None,
                   look_for_keys=not (key_file or password), timeout=20)
    return client, client.open_sftp()


def remote_bytes(sftp, path):
    try:
        with sftp.open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def ensure_dir(sftp, d):
    parts, cur = [p for p in d.split("/") if p], "/" if d.startswith("/") else ""
    for p in parts:
        cur = posixpath.join(cur, p)
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)


def put_verified(sftp, local_bytes, path, want_hash):
    tmp = path + ".deploying"
    ensure_dir(sftp, posixpath.dirname(path))
    with sftp.open(tmp, "wb") as f:
        f.write(local_bytes)
    try:
        sftp.posix_rename(tmp, path)
    except (IOError, AttributeError):
        try:
            sftp.remove(path)
        except FileNotFoundError:
            pass
        sftp.rename(tmp, path)
    got = sha256_bytes(remote_bytes(sftp, path) or b"")
    if got != want_hash:
        raise SystemExit(f"HASH MISMATCH on {path}: local {want_hash[:16]}, server {got[:16]}. Deploy stopped; "
                         f"roll back with the backup folder printed above.")


def purge(urls):
    zone, token = os.environ.get("CF_ZONE_ID"), os.environ.get("CF_API_TOKEN")
    if not urls:
        return
    if not (zone and token):
        print(f"Cloudflare not configured: purge these {len(urls)} URLs by hand:\n  " + "\n  ".join(urls))
        return
    for batch in chunks(urls):
        req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/zones/{zone}/purge_cache",
                                     data=json.dumps({"files": batch}).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.load(r)
        if not body.get("success"):
            raise SystemExit(f"Cloudflare purge failed: {body.get('errors')}")
    print(f"Purged {len(urls)} URL(s) from Cloudflare.")


# ---- commands ----------------------------------------------------------------------------------------------
def deploy(folder, dry_run):
    root, site = setting("REMOTE_ROOT"), setting("SITE_URL")
    files = manifest(folder)
    if not files:
        sys.exit(f"No files in {folder}")
    client, sftp = connect()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = HERE / "backups" / stamp
    changed = []
    try:
        for rel, h in files:
            path = remote_path(root, rel)
            live = remote_bytes(sftp, path)
            if live is not None and sha256_bytes(live) == h:
                continue
            changed.append(rel)
            print(f"{'would update' if dry_run else 'update'}  {rel}  ({'new' if live is None else 'changed'}, sha256 {h[:16]})")
            if dry_run:
                continue
            if live is not None:
                dest = backup_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(live)
            put_verified(sftp, (Path(folder) / rel).read_bytes(), path, h)
    finally:
        sftp.close()
        client.close()
    if not changed:
        print("Server already matches. Nothing to do.")
        return
    if dry_run:
        print(f"Dry run: {len(changed)} file(s) would change. Nothing was uploaded.")
        return
    (HERE / "backups").mkdir(exist_ok=True)
    (HERE / "backups" / f"{stamp}.json").write_text(json.dumps({"deployed": changed, "backup": str(backup_dir)}, indent=2))
    print(f"Deployed and verified {len(changed)} file(s). Backup of replaced files: {backup_dir}")
    purge([u for rel in changed for u in urls_for(site, rel)])


def rollback(backup_dir):
    root, site = setting("REMOTE_ROOT"), setting("SITE_URL")
    files = manifest(backup_dir)
    client, sftp = connect()
    try:
        for rel, h in files:
            put_verified(sftp, (Path(backup_dir) / rel).read_bytes(), remote_path(root, rel), h)
            print(f"restored  {rel}")
    finally:
        sftp.close()
        client.close()
    purge([u for rel, _ in files for u in urls_for(site, rel)])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", nargs="?", help="local folder to deploy (its layout mirrors the web root)")
    ap.add_argument("--dry-run", action="store_true", help="show what would change; upload nothing")
    ap.add_argument("--rollback", metavar="BACKUP_DIR", help="restore the files in a backup folder")
    a = ap.parse_args()
    load_env()
    if a.rollback:
        rollback(a.rollback)
    elif a.folder:
        deploy(a.folder, a.dry_run)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
