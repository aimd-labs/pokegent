#!/usr/bin/env python3
"""Optional one-shot, idle-guarded progress review; never controls the game or owner lifecycle."""

import argparse
import fcntl
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from PIL import Image

PROMPT = (
    "Pokegent progress review: read fresh supported runtime status, the current objective and "
    "your private notes. Diagnose any legality pause immediately and set a fresh, checkable "
    "successor objective within minutes through the supported objective API with revision CAS. "
    "Continue authorized progress through the legal executor and retain every legality check. "
    "Record uncertain state in your notes. No further GO is needed. Do not send raw game input "
    "or control services. This idle-epoch review may arrive twice; treat it as one."
)
LIMIT = 1024 * 1024
VALID_FOR = 2


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url):
    deadline = time.monotonic() + 3
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=2) as response:
        if response.status != 200:
            raise ValueError("the bridge did not answer with 200")
        chunks, total = [], 0
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError("live probe deadline")
            chunk = response.read1(65536)
            if not chunk:
                return response.headers, b"".join(chunks)
            total += len(chunk)
            if total > LIMIT:
                raise ValueError("oversized live response")
            chunks.append(chunk)


def number(value):
    return type(value) in {int, float} and math.isfinite(value)


def media_available(port):
    # A socket timeout cannot bound DNS, headers or decoding. Kill/reap the whole probe.
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--media-probe", str(port)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=3, check=True, close_fds=True,
    )
    return json.loads(result.stdout)


def media_evidence(port):
    """Until when the agent bridge proves a living game; 0 when it does not.

    ``/screenshot`` is read from the emulator for every request and refused when the emulator does
    not answer, so a picture between two good ``/status`` answers cannot be an old one.
    """
    def running():
        headers, body = fetch(f"http://127.0.0.1:{port}/status")
        if headers.get_content_type() != "application/json":
            raise ValueError("expected a JSON status from the bridge")
        return json.loads(body)["status"] in {"running", "waiting_for_choice"}

    valid_until = time.time() + VALID_FOR
    if not running():
        return 0
    headers, body = fetch(f"http://127.0.0.1:{port}/screenshot")
    if headers.get_content_type() != "image/png":
        return 0
    with Image.open(io.BytesIO(body)) as picture:
        if picture.format != "PNG" or picture.size != (240, 160):
            return 0
        picture.verify()
    return valid_until if running() and valid_until > time.time() else 0


def core(hc, *args):
    with tempfile.TemporaryFile() as output:
        subprocess.run([hc, *args], stdin=subprocess.DEVNULL, stdout=output,
                       stderr=subprocess.DEVNULL, timeout=5, check=True)
        output.seek(0)
        raw = output.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("oversized Core response")
        return json.loads(raw)


def epoch(value, now):
    """Installed Core Terminal schema: status_ms is ms since epoch, not a screen heuristic."""
    if (value["state"] != "live" or value["status"]["state"] != "idle"
            or value["status"].get("app") != "hermes"):
        return None
    created, idle, pid = value["created_ms"], value["status_ms"], value["pid"]
    foreground = value["foreground"]["pid"]
    if (any(type(x) is not int or x <= 0 for x in (created, idle, pid, foreground))
            or not created <= idle < now * 1000 - 300000):
        return None
    return [value["address"], created, pid, foreground, idle]


def private_directory(directory):
    if directory.resolve() != directory:
        raise ValueError("heartbeat state requires an absolute canonical directory")
    if any((parent / ".git").is_file() or (parent / ".git/HEAD").is_file()
           for parent in (directory, *directory.parents)):
        raise ValueError("heartbeat state must be outside Git checkouts")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    stat = directory.stat()
    if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise ValueError("heartbeat state requires a canonical private owner directory")


def private_open(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    import stat
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        os.close(fd)
        raise ValueError("unsafe heartbeat state file")
    return os.fdopen(fd, "r+")


def commit_receipt(directory, key):
    fd, name = tempfile.mkstemp(prefix=".receipt-", dir=directory)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(key, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, directory / "receipt.json")
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(name).unlink(missing_ok=True)


def heartbeat(directory, target, port, hc="hc", *, query=core, media=media_available):
    private_directory(directory)
    with private_open(directory / "heartbeat.lock") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        original = epoch(query(hc, "get", "--json", target), time.time())
        if original is None:
            return False
        key = [target, *original]
        receipt = directory / "receipt.json"
        if receipt.exists() or receipt.is_symlink():
            with private_open(receipt) as source:
                raw = source.read(4097)
                if len(raw) > 4096:
                    raise ValueError("invalid receipt")
                if json.loads(raw) == key:
                    return False
        valid_until = media(port)
        if not number(valid_until) or valid_until <= time.time():
            return False
        if epoch(query(hc, "get", "--json", target), time.time()) != original:
            return False
        if time.time() >= valid_until:
            return False
        review_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        # The final operation atomically guards idle. Never use force or an unguarded transport.
        accepted = query(hc, "send", "--json", "--if", "idle", target,
                         PROMPT + " Review id: " + review_id)
        if (accepted.get("status") != "idle" or type(accepted.get("turn")) is not int
                or accepted["turn"] < 0):
            return False
        commit_receipt(directory, key)  # accepted-send/write failure is explicitly at least once
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--target", required=True)
    parser.add_argument("--port", type=int, default=19760, help="agent bridge port on this host")
    parser.add_argument("--dashboard", help=argparse.SUPPRESS)
    parser.add_argument("--stream", help=argparse.SUPPRESS)
    parser.add_argument("--hc", default="hc")
    args = parser.parse_args()
    if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+/)?t[0-9a-z]+", args.target):
        parser.error("use a stable Core terminal address, not a mutable name")
    if args.dashboard or args.stream:
        parser.error("--dashboard and --stream were removed with the dashboard; "
                     "use --port with the agent bridge port")
    try:
        heartbeat(args.state, args.target, args.port, args.hc)
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        print("owner heartbeat suppressed: unavailable or unsupported evidence/state",
              file=sys.stderr)
        return 75


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--media-probe":
        print(json.dumps(media_evidence(sys.argv[2])))
    else:
        raise SystemExit(main())
