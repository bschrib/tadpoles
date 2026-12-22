# Tadpoles downloader

Saves every photo and video Tadpoles.com has for your kids, in the original file, with the
date and caption written into it.

**Run it before your child's last day.** Tadpoles removes a child's whole history from the
parent account once they leave.

## Run

Needs [uv](https://docs.astral.sh/uv/) and `exiftool` (`brew install uv exiftool`).

```sh
read -r TADPOLES_EMAIL; read -rs TADPOLES_PASSWORD; export TADPOLES_EMAIL TADPOLES_PASSWORD
uv run py/app.py /path/to/images
```

Use a Tadpoles password, not a Google sign-in. "Forgot password" on tadpoles.com sets one.
The session is saved in `state/session.json`, so later runs skip the password until it expires.

Re-running only fetches what is missing. The last line says `saved N of N`; if anything is
missing it lists what and exits 1.

## What you get

```
images/2026/2026-12-18/20261218163533_Name.png   # name is UTC time + child
images/events-2026-12-22.json                    # notes, daily reports, captions
```

The layout matches [tadpoles-backup](https://github.com/leocov-dev/tadpoles-backup) (now
archived), so this can top up a folder made with it.

## Test

```sh
uv run py/test_app.py   # also needs ffmpeg
```
