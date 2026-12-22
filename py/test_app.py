# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.32", "pytest"]
# ///
"""Run with: uv run py/test_app.py

Drives the real client against a local HTTP server that speaks the Tadpoles API.
"""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

import app

NOON = 1797621000  # 2026-12-18 14:10 in New York


def event(key, attachments, when=NOON, **extra):
    return {"key": key, "type": "Activity", "event_time": when, "tz": "America/New_York",
            "parent_member_display": "Pat", "comment": "",
            "new_attachments": [{"key": a, "mime_type": "image/jpeg"} for a in attachments],
            **extra}


@pytest.fixture(scope="session")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    made = {}
    for name, extra in {"a.jpg": [], "b.png": [], "v.mp4": ["-pix_fmt", "yuv420p"]}.items():
        src = "testsrc=size=64x64:duration=1:rate=5"
        frames = [] if name.endswith("mp4") else ["-frames:v", "1"]
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", src,
                        *frames, *extra, str(d / name)], check=True)
        made[name] = (d / name).read_bytes()
    return made


@pytest.fixture
def server(files, monkeypatch, tmp_path, tmp_path_factory):
    state = {"pages": [], "media": {}, "fail_once": set(), "downloads": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body=b"{}", cookie=None):
            self.send_response(status)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            if self.path == "/auth/login":
                ok = form["password"] == ["right"]
                self.reply(200 if ok else 401, cookie="s=login; Path=/" if ok else None)
            else:
                ok = "s=login" in self.headers.get("Cookie", "")
                self.reply(200 if ok else 401, cookie="s=admitted; Path=/" if ok else None)

        def do_GET(self):
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            if "s=admitted" not in self.headers.get("Cookie", ""):
                return self.reply(401)
            if url.path.endswith("/parameters"):
                return self.reply(200, json.dumps({"first_event_time": 1.0}).encode())
            if url.path.endswith("/events"):
                n = int(query.get("cursor", 0))
                more = str(n + 1) if n + 1 < len(state["pages"]) else None
                return self.reply(200, json.dumps(
                    {"events": state["pages"][n], "cursor": more}).encode())
            key = query["key"]
            state["downloads"].append(key)
            if key in state["fail_once"]:
                state["fail_once"].remove(key)
                return self.reply(503)
            if key not in state["media"]:
                return self.reply(404)
            self.reply(200, state["media"][key])

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(app, "BASE", f"http://127.0.0.1:{httpd.server_port}")
    monkeypatch.setattr(app, "SESSION_FILE", tmp_path_factory.mktemp("state") / "session.json")
    monkeypatch.setenv("TADPOLES_EMAIL", "a@example.com")
    monkeypatch.setenv("TADPOLES_PASSWORD", "right")
    monkeypatch.setattr(sys, "argv", ["app.py", str(tmp_path)])
    yield state
    httpd.shutdown()


def saved(out):
    return sorted(p for p in out.rglob("*") if p.is_file() and p.suffix != ".json")


def tags(path, *names):
    out = subprocess.run(["exiftool", "-j", *names, str(path)], capture_output=True, check=True)
    return json.loads(out.stdout)[0]


def test_every_page_and_every_photo_in_the_same_second_is_saved(server, files, tmp_path):
    server["pages"] = [[event("e1", ["k1", "k2"])], [event("e2", ["k3"])], [event("e3", [])]]
    server["media"] = {"k1": files["a.jpg"], "k2": files["a.jpg"], "k3": files["b.png"]}
    app.main()
    names = saved(tmp_path)
    assert [p.suffix for p in names].count(".jpg") == 2
    assert [p.suffix for p in names].count(".png") == 1  # labelled jpeg by the API
    assert all(p.parent == tmp_path / "2026" / "2026-12-18" for p in names)


def test_tops_up_an_existing_tadpoles_backup_archive(server, files, tmp_path):
    old = tmp_path / "2026" / "2026-12-18" / "20261218191000_Pat.jpg"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"already here")
    server["pages"] = [[event("old", ["k1"]), event("new", ["k2"], when=NOON + 1)]]
    server["media"] = {"k1": files["b.png"], "k2": files["a.jpg"]}
    app.main()
    assert [p.name for p in saved(tmp_path)] == ["20261218191000_Pat.jpg", "20261218191001_Pat.jpg"]
    assert old.read_bytes() == b"already here"


def test_newsletters_are_skipped(server, files, tmp_path):
    server["pages"] = [[event("n", ["logo"], type="FamilyReport"), event("e", ["k"])]]
    server["media"] = {"k": files["a.jpg"]}
    app.main()
    assert server["downloads"] == ["k"]


def test_saved_session_needs_no_password(server, files, tmp_path, monkeypatch):
    server["pages"] = [[event("e", ["k"])]]
    server["media"] = {"k": files["a.jpg"]}
    app.main()
    assert app.SESSION_FILE.stat().st_mode & 0o777 == 0o600
    monkeypatch.delenv("TADPOLES_PASSWORD")
    app.main()


def test_photo_date_and_caption(server, files, tmp_path):
    server["pages"] = [[event("e", ["k"], comment="Holiday party! 🎄")]]
    server["media"] = {"k": files["a.jpg"]}
    app.main()
    got = tags(saved(tmp_path)[0], "-DateTimeOriginal", "-OffsetTimeOriginal", "-Description")
    assert got["DateTimeOriginal"] == "2026:12:18 14:10:00"
    assert got["OffsetTimeOriginal"] == "-05:00"
    assert got["Description"] == "Holiday party! 🎄"


def test_video_date(server, files, tmp_path):
    server["pages"] = [[event("e", ["k"])]]
    server["media"] = {"k": files["v.mp4"]}
    app.main()
    got = tags(saved(tmp_path)[0], "-QuickTime:CreateDate", "-Keys:CreationDate")
    assert got["CreateDate"] == "2026:12:18 19:10:00"
    assert got["CreationDate"] == "2026:12:18 14:10:00-05:00"


def test_rerun_downloads_nothing_new(server, files, tmp_path):
    server["pages"] = [[event("e", ["k"])]]
    server["media"] = {"k": files["a.jpg"]}
    app.main()
    app.main()
    assert server["downloads"] == ["k"]


def test_server_error_is_retried(server, files, tmp_path):
    server["pages"] = [[event("e", ["k"])]]
    server["media"] = {"k": files["a.jpg"]}
    server["fail_once"] = {"k"}
    app.main()
    assert len(saved(tmp_path)) == 1


@pytest.mark.parametrize("body", [None, b"<html>please log in</html>"])
def test_anything_missing_fails_the_run(server, files, tmp_path, body, capsys):
    server["pages"] = [[event("e", ["good", "bad"])]]
    server["media"] = {"good": files["a.jpg"], **({"bad": body} if body else {})}
    with pytest.raises(SystemExit) as exc:
        app.main()
    assert exc.value.code == 1
    assert "saved 1 of 2" in capsys.readouterr().out
    assert len(saved(tmp_path)) == 1


def test_wrong_password_stops_before_writing(server, tmp_path, monkeypatch):
    monkeypatch.setenv("TADPOLES_PASSWORD", "wrong")
    with pytest.raises(SystemExit, match="401"):
        app.main()
    assert saved(tmp_path) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
