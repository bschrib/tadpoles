# Tadpoles downloader

One script, `py/app.py`, on Tadpoles' private mobile API. Tests: `uv run py/test_app.py`.

## Gotchas
- Tadpoles drops a child's whole history once they leave, so the feed shrinks. Never prune an
  archive to match it, and never overwrite an older `events-*.json`.
- `mime_type` from the API is unreliable: PNGs are labelled `image/jpeg`. Detect from the bytes.
- `FamilyReport` events are monthly newsletters (a logo and stock HLS videos), skipped on purpose.
- Two photos can share a child and second. Those get a key-hash suffix; tadpoles-backup
  silently kept only one.
- File names use UTC, embedded dates use the event's own timezone.
- Some originals really are 480x640; both attachment endpoints return the same bytes.
