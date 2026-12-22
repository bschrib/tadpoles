# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.32"]
# ///
"""Download every photo and video Tadpoles has for your kids, at original quality.

Uses the same private API as the Tadpoles mobile app. Folders and file names match
leocov-dev/tadpoles-backup, so it can top up an archive made with that tool. Safe to
re-run: files already saved are skipped. Exits non-zero if anything is missing.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

BASE = "https://www.tadpoles.com"
IMAGE_EXTS = {"jpg", "jpeg", "png", "heic", "gif", "webp", "tif", "tiff"}
VIDEO_EXTS = {"mp4", "mov", "m4v", "3gp"}
WORKERS = 4
SESSION_FILE = Path(__file__).resolve().parent.parent / "state" / "session.json"


class ApiError(Exception):
    pass


def request(session, method, path, **kwargs):
    """Call Tadpoles, retrying dropped connections, rate limits and server errors."""
    for attempt in range(5):
        try:
            resp = session.request(method, BASE + path, timeout=120, **kwargs)
        except (requests.ConnectionError, requests.Timeout) as exc:
            error = type(exc).__name__
        else:
            if resp.ok:
                return resp
            error = f"HTTP {resp.status_code}"
            if resp.status_code != 429 and resp.status_code < 500:
                break
        if attempt < 4:
            time.sleep(2**attempt)
    raise ApiError(f"{method} {path}: {error}")


def login(session, email, password):
    request(session, "POST", "/auth/login",
            data={"service": "tadpoles", "email": email, "password": password})


def sign_in(session, tz):
    """Reuse the saved session if it still works, else log in with the env credentials."""
    if SESSION_FILE.exists():
        session.cookies.update(json.loads(SESSION_FILE.read_text()))
        try:
            return request(session, "GET", "/remote/v1/parameters").json()
        except ApiError:
            session.cookies.clear()
    try:
        email, password = os.environ["TADPOLES_EMAIL"], os.environ["TADPOLES_PASSWORD"]
    except KeyError as exc:
        sys.exit(f"no working saved session; set {exc.args[0]}")
    login(session, email, password)
    admit(session, tz)
    params = request(session, "GET", "/remote/v1/parameters").json()
    SESSION_FILE.parent.mkdir(exist_ok=True)
    SESSION_FILE.touch(mode=0o600)
    SESSION_FILE.write_text(json.dumps(session.cookies.get_dict()))
    return params


def admit(session, tz):
    """Swap the login cookie for one the rest of the API accepts."""
    request(session, "POST", "/remote/v1/athome/admit", data={
        "state": "client", "os_name": "iphone", "app_version": "8.10.24",
        "ostype": "64bit", "tz": tz, "battery_level": "-1", "locale": "en",
        "logged_in": "0", "v": "2",
        "mac": "00000000-0000-0000-0000-000000000000",
        "device_id": "00000000-0000-0000-0000-000000000000",
    })


def fetch_events(session, earliest, latest):
    events, cursor = [], ""
    while True:
        page = request(session, "GET", "/remote/v1/events", params={
            "num_events": 100, "state": "client", "direction": "range",
            "earliest_event_time": int(earliest), "latest_event_time": int(latest),
            "cursor": cursor,
        }).json()
        events += page["events"]
        print(f"\r{len(events)} events", end="", flush=True)
        cursor = page.get("cursor")
        if not cursor:
            print()
            return events


def list_media(events, default_tz):
    """One entry per distinct attachment, oldest first."""
    media = {}
    for event in sorted(events, key=lambda e: e["event_time"]):
        # Monthly curriculum newsletters: a Tadpoles logo and stock videos, no kids.
        if event["type"] == "FamilyReport":
            continue
        taken = datetime.fromtimestamp(event["event_time"], timezone.utc)
        child = event.get("parent_member_display") or ""
        for attachment in event.get("new_attachments") or []:
            media.setdefault(attachment["key"], {
                "key": attachment["key"],
                "event": event["key"],
                "taken": taken.astimezone(ZoneInfo(event.get("tz") or default_tz)),
                "comment": event.get("comment") or "",
                "folder": f"{taken:%Y/%Y-%m-%d}",
                "name": f"{taken:%Y%m%d%H%M%S}_{child.replace('/', '-')}",
            })
    # Two photos of one child in the same second would overwrite each other.
    names = Counter(m["name"] for m in media.values())
    for m in media.values():
        if names[m["name"]] > 1:
            m["name"] += "_" + hashlib.sha256(m["key"].encode()).hexdigest()[:8]
    return list(media.values())


def saved_names(out):
    return {p.stem for p in out.rglob("*") if p.suffix.lower()[1:] in IMAGE_EXTS | VIDEO_EXTS}


def exiftool(*args):
    return subprocess.run(["exiftool", *args], capture_output=True, text=True)


def write_metadata(path, ext, item):
    """Set the capture date and caption. Pixels and any existing photo tags are kept."""
    taken = item["taken"]
    local = f"{taken:%Y:%m:%d %H:%M:%S}"
    offset = taken.isoformat()[-6:]
    if ext in IMAGE_EXTS:
        args = ["-wm", "cg", f"-AllDates={local}", f"-OffsetTimeOriginal={offset}"]
        caption = "-XMP-dc:Description="
    else:
        utc = f"{taken.astimezone(timezone.utc):%Y:%m:%d %H:%M:%S}"
        args = [f"-{tag}={utc}" for tag in (
            "QuickTime:CreateDate", "QuickTime:ModifyDate",
            "TrackCreateDate", "MediaCreateDate")]
        args.append(f"-Keys:CreationDate={local}{offset}")
        caption = "-Keys:Description="
    if item["comment"]:
        args.append(caption + item["comment"])
    result = exiftool("-q", "-overwrite_original", *args, str(path))
    if result.returncode:
        print(f"\nno metadata written to {path.name}: {result.stderr.strip()}")


def download(session, item, out, tmp):
    resp = request(session, "GET", "/remote/v1/obj_attachment",
                   params={"obj": item["event"], "key": item["key"]})
    local = tmp / item["name"]
    local.write_bytes(resp.content)

    # Tadpoles' mime types are unreliable (PNGs labelled jpeg), so ask the bytes.
    ext = exiftool("-s3", "-FileTypeExtension", str(local)).stdout.strip().lower()
    if ext not in IMAGE_EXTS | VIDEO_EXTS:
        raise ApiError(f"got {ext or 'unrecognised data'}, not a photo or video")
    write_metadata(local, ext, item)
    os.utime(local, (item["taken"].timestamp(),) * 2)

    # Copy then rename, so an interrupted run never leaves a half-written photo.
    folder = out / item["folder"]
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / (item["name"] + ".part")
    shutil.copy2(local, part)
    part.rename(folder / f"{item['name']}.{ext}")
    local.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path, help="folder that holds the year folders")
    parser.add_argument("--tz", default="America/New_York",
                        help="timezone for events that don't carry one")
    parser.add_argument("--limit", type=int, help="only fetch the newest N files")
    args = parser.parse_args()

    session = requests.Session()
    try:
        params = sign_in(session, args.tz)
        events = fetch_events(session, params["first_event_time"], time.time())
    except ApiError as exc:
        sys.exit(f"Tadpoles: {exc}")

    args.output.mkdir(parents=True, exist_ok=True)
    # Dated, because Tadpoles drops a child's whole history once they leave: a later
    # run can return less than this one did.
    log = args.output / f"events-{datetime.now():%Y-%m-%d}.json"
    log.write_text(json.dumps(events, indent=1))

    media = list_media(events, args.tz)
    if args.limit:
        media = media[-args.limit:]
    already = saved_names(args.output)
    todo = [m for m in media if m["name"] not in already]
    print(f"{len(media)} photos and videos, {len(media) - len(todo)} already saved")

    def fetch(item):
        try:
            download(session, item, args.output, tmp)
        except (ApiError, OSError, requests.RequestException) as exc:
            return f"{item['name']}: {exc}"

    errors = []
    with tempfile.TemporaryDirectory() as tmpdir, ThreadPoolExecutor(WORKERS) as pool:
        tmp = Path(tmpdir)
        for done, error in enumerate(pool.map(fetch, todo), 1):
            if error:
                errors.append(error)
            print(f"\r{done}/{len(todo)}", end="", flush=True)
    print()

    already = saved_names(args.output)
    missing = [m for m in media if m["name"] not in already]
    print(f"saved {len(media) - len(missing)} of {len(media)} to {args.output}")
    if missing:
        print("\n".join(errors))
        sys.exit(1)


if __name__ == "__main__":
    main()
