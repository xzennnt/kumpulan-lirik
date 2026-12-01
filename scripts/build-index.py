#!/usr/bin/env python3
"""Generate lyrics/index.json for the kumpulan-lirik repo.

Reads per-track metadata from scripts/tracks.json, verifies each .lrc file
exists, cross-checks any [ti]/[ar]/[al]/[length] headers present in the file
(the sidecar wins on conflict), and writes lyrics/index.json with the
normalized match keys.

The normalize() function here MUST stay identical to normalize_key() in
src/providers/kumpulanlirik.rs (MiniLyricsV2 fork). Rules:
  1. macrons expanded (o -> ou, a -> aa, ...)
  2. full-width ASCII (U+FF01..U+FF5E) folded to half-width (- 0xFEE0)
  3. ALL whitespace removed (bridges "Shiawasena Kioku" / "Shiawase na Kioku")
  4. punctuation removed (NORMALIZE_PUNCT, same set as the Rust side)
  5. Unicode lowercase
CJK characters pass through unchanged; kanji titles match via the
title_kanji variant, not transliteration.

Usage (from the repo root):
    python3 scripts/build-index.py [--lyrics-dir lyrics] [--tracks scripts/tracks.json] [--out lyrics/index.json]

Exit code non-zero if any .lrc file under the lyrics dir is missing from
tracks.json, any listed file is missing on disk, or a file's last timestamp
exceeds its declared duration. This is deliberate: the GitHub Action that
runs this script must fail loudly instead of publishing a broken index.
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Punctuation removed by normalize(). MUST match is_removed_punct() in
# src/providers/kumpulanlirik.rs exactly (same code points).
NORMALIZE_PUNCT = set(
    "-–—‐〜~・･×"
    "'’‘\"“”"
    ".,()「」『』｢｣[]!?:;/\\|_。、"
)

MACRONS = str.maketrans({
    "ā": "aa", "Ā": "aa",
    "ī": "ii", "Ī": "ii",
    "ū": "uu", "Ū": "uu",
    "ē": "ee", "Ē": "ee",
    "ō": "ou", "Ō": "ou",
})

TIMESTAMP_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
HEADER_RE = re.compile(r"^\[(ti|ar|al|length):(.*)\]\s*$")


def normalize(s: str) -> str:
    s = s.translate(MACRONS)
    out = []
    for ch in s:
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:
            ch = chr(o - 0xFEE0)
        if ch.isspace() or ch in NORMALIZE_PUNCT:
            continue
        out.append(ch.lower())
    return "".join(out)


def parse_lrc_headers(path: Path):
    """Return (headers dict, last_timestamp_seconds or None)."""
    headers = {}
    last_ts = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = HEADER_RE.match(line.strip())
        if m:
            headers[m.group(1)] = m.group(2).strip()
            continue
        m = TIMESTAMP_RE.match(line.strip())
        if m:
            last_ts = int(m.group(1)) * 60 + float(m.group(2))
    return headers, last_ts


def parse_length(value: str):
    """'[length]' value 'mm:ss.xx' -> seconds (float), or None."""
    m = re.match(r"^(\d+):(\d+(?:\.\d+)?)$", value.strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + float(m.group(2))


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate lyrics/index.json")
    ap.add_argument("--lyrics-dir", default="lyrics")
    ap.add_argument("--tracks", default="scripts/tracks.json")
    ap.add_argument("--out", default="lyrics/index.json")
    args = ap.parse_args()

    lyrics_dir = Path(args.lyrics_dir)
    tracks_path = Path(args.tracks)
    out_path = Path(args.out)

    tracks = json.loads(tracks_path.read_text(encoding="utf-8"))["tracks"]
    errors = []

    on_disk = sorted(p for p in lyrics_dir.rglob("*.lrc"))
    listed = {t["file"] for t in tracks}
    for p in on_disk:
        try:
            rel = p.relative_to(lyrics_dir.parent).as_posix()
        except ValueError:
            rel = p.as_posix()
        if rel not in listed:
            errors.append(f"unlisted .lrc file (add it to tracks.json): {rel}")

    entries = []
    for t in sorted(tracks, key=lambda x: x["file"]):
        rel = t["file"]
        path = Path(rel)
        if not path.is_file():
            # try relative to the lyrics dir's parent (repo root)
            path = lyrics_dir.parent / rel
        if not path.is_file():
            errors.append(f"listed file missing on disk: {rel}")
            continue
        headers, last_ts = parse_lrc_headers(path)
        # Cross-check headers when present (sidecar wins, warn only).
        checks = {"ti": t["title"], "ar": t["artist"], "al": t["album"]}
        for key, expected in checks.items():
            if key in headers and headers[key] != expected:
                print(
                    f"warning: {rel} header [{key}:{headers[key]}] != "
                    f"tracks.json {expected!r} (using tracks.json)",
                    file=sys.stderr,
                )
        if "length" in headers:
            hlen = parse_length(headers["length"])
            if hlen is not None and abs(hlen - t["duration"]) > 1.5:
                print(
                    f"warning: {rel} header [length:{headers['length']}] "
                    f"!= tracks.json duration {t['duration']}s",
                    file=sys.stderr,
                )
        if last_ts is not None and last_ts > t["duration"] + 1:
            errors.append(
                f"{rel}: last timestamp {last_ts:.2f}s exceeds duration "
                f"{t['duration']}s"
            )
        title_kanji = t.get("title_kanji")
        entries.append({
            "file": rel,
            "title": t["title"],
            "title_kanji": title_kanji,
            "title_norm": normalize(t["title"]),
            "title_kanji_norm": normalize(title_kanji) if title_kanji else None,
            "artist": t["artist"],
            "artist_norm": normalize(t["artist"]),
            "album": t["album"],
            "duration": t["duration"],
            "lrclib_id": t.get("lrclib_id"),
        })

    if errors:
        for e in errors:
            print(f"error: {e}", file=sys.stderr)
        return 1

    index = {
        "version": 1,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tracks": entries,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {out_path} ({len(entries)} tracks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
