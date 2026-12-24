#!/usr/bin/env python3
"""Check live Google Play version codes and upload signed AABs (Phone & Wear OS).

Reads Google Play Developer API credentials strictly from the environment
(never committed to git):

    PLAY_SERVICE_ACCOUNT_JSON       Path to the service-account JSON key file
    PLAY_SERVICE_ACCOUNT_JSON_DATA  Alternative: raw JSON string

Prerequisites:
    pip install google-api-python-client google-auth

Examples:
    python3 kotlin-devkit/scripts/play_upload.py check --package org.comichao.orgday
    python3 kotlin-devkit/scripts/play_upload.py upload --package org.comichao.orgday \
        --phone releases/play-upload-0.5.1/orgday-0.5.1-release.aab \
        --wear  releases/play-upload-0.5.1/orgday-wear-0.5.1-release.aab \
        --track production --notes releases/play-upload-0.5.1/release-notes.txt
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_SCOPE = "https://www.googleapis.com/auth/androidpublisher"


def _credentials():
    try:
        from google.oauth2 import service_account
    except ImportError:
        sys.exit(
            "Missing dependency — install with:\n"
            "  pip install google-api-python-client google-auth"
        )
    json_data = os.environ.get("PLAY_SERVICE_ACCOUNT_JSON_DATA")
    json_path = os.environ.get("PLAY_SERVICE_ACCOUNT_JSON")
    if json_data:
        return service_account.Credentials.from_service_account_info(
            json.loads(json_data), scopes=[_SCOPE]
        )
    if json_path:
        p = Path(json_path).expanduser()
        if not p.is_file():
            sys.exit(f"PLAY_SERVICE_ACCOUNT_JSON file not found: {p}")
        return service_account.Credentials.from_service_account_file(
            str(p), scopes=[_SCOPE]
        )
    sys.exit(
        "Set PLAY_SERVICE_ACCOUNT_JSON (path to git-ignored service-account key) "
        "in env.mk or your environment."
    )


def _service():
    try:
        from googleapiclient.discovery import build
    except ImportError:
        sys.exit(
            "Missing dependency — install with:\n"
            "  pip install google-api-python-client google-auth"
        )
    return build("androidpublisher", "v3", credentials=_credentials())


def _highest_codes(edits, package: str, edit_id: str) -> tuple[int, int, list[tuple[str, str, list[int]]]]:
    """Return (max_phone_code, max_wear_code, track_summary_rows)."""
    tracks = edits.tracks().list(packageName=package, editId=edit_id).execute().get("tracks", [])
    max_phone = 0
    max_wear = 0
    rows: list[tuple[str, str, list[int]]] = []
    for t in tracks:
        name = t.get("track", "")
        is_wear = name.startswith("wear:")
        for rel in t.get("releases", []):
            codes = sorted(int(c) for c in rel.get("versionCodes", []))
            if not codes:
                continue
            status = rel.get("status", "")
            rows.append((name, status, codes))
            if is_wear:
                max_wear = max(max_wear, max(codes))
            else:
                max_phone = max(max_phone, max(codes))
    return max_phone, max_wear, rows


def cmd_check(args: argparse.Namespace) -> int:
    service = _service()
    edits = service.edits()
    edit_id = edits.insert(packageName=args.package, body={}).execute()["id"]
    try:
        max_phone, max_wear, rows = _highest_codes(edits, args.package, edit_id)
        print(f"Package: {args.package}")
        if not rows:
            print("  (no releases found on any track)")
        for track, status, codes in rows:
            print(f"  {track:<20} {status:<12} versionCodes={codes}")
        next_phone = max(max_phone + 1, (max_wear - 1000 + 1) if max_wear >= 1000 else 1)
        print(f"Highest live codes : phone={max_phone}, wear={max_wear}")
        print(f"Suggested next code: phone={next_phone} (wear Play bundle={next_phone + 1000})")
    finally:
        edits.delete(packageName=args.package, editId=edit_id).execute()
    return 0


def _read_notes(path: str | None, lang: str) -> list[dict] | None:
    if not path:
        return None
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        return None
    if len(text) > 500:
        sys.exit(f"Release notes exceed Google Play's 500-char limit ({len(text)} chars): {path}")
    return [{"language": lang, "text": text}]


def cmd_upload(args: argparse.Namespace) -> int:
    if not args.phone and not args.wear:
        sys.exit("Pass at least one of --phone <.aab> or --wear <.aab>.")
    from googleapiclient.http import MediaFileUpload

    notes = _read_notes(args.notes, args.lang)
    service = _service()
    edits = service.edits()
    edit_id = edits.insert(packageName=args.package, body={}).execute()["id"]
    print(f"Opened edit {edit_id} for {args.package}")

    try:
        max_phone, max_wear, _ = _highest_codes(edits, args.package, edit_id)
        status = "draft" if args.draft else "completed"

        def upload_one(aab: str, track: str, current_max: int) -> None:
            p = Path(aab)
            if not p.is_file():
                sys.exit(f"Bundle not found: {p}")
            media = MediaFileUpload(str(p), mimetype="application/octet-stream", resumable=True)
            res = edits.bundles().upload(packageName=args.package, editId=edit_id, media_body=media).execute()
            code = int(res["versionCode"])
            print(f"Uploaded {p.name} (versionCode={code})")
            if code <= current_max:
                sys.exit(f"Uploaded versionCode {code} is not higher than current max {current_max} on {track}")
            release: dict = {"versionCodes": [str(code)], "status": status}
            if notes:
                release["releaseNotes"] = notes
            edits.tracks().update(
                packageName=args.package,
                editId=edit_id,
                track=track,
                body={"releases": [release]},
            ).execute()
            print(f"Assigned versionCode={code} -> track '{track}' ({status})")

        if args.phone:
            upload_one(args.phone, args.track, max_phone)
        if args.wear:
            wear_track = args.track if args.track.startswith("wear:") else f"wear:{args.track}"
            upload_one(args.wear, wear_track, max_wear)

        edits.commit(packageName=args.package, editId=edit_id).execute()
        print("Committed edit to Google Play Console.")
    except BaseException:
        try:
            edits.delete(packageName=args.package, editId=edit_id).execute()
        except Exception:
            pass
        raise
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Show highest live Play version codes across Phone & Wear tracks")
    p_check.add_argument("--package", required=True, help="Application ID (e.g. org.comichao.orgday)")
    p_check.set_defaults(func=cmd_check)

    p_up = sub.add_parser("upload", help="Upload signed phone and/or Wear OS .aab bundles to Play Console")
    p_up.add_argument("--package", required=True, help="Application ID (e.g. org.comichao.orgday)")
    p_up.add_argument("--phone", help="Path to phone release .aab")
    p_up.add_argument("--wear", help="Path to Wear OS release .aab (built with -PplayBundle)")
    p_up.add_argument("--track", default="production", help="Track name (default: production)")
    p_up.add_argument("--notes", help="Path to UTF-8 release notes file (<= 500 chars)")
    p_up.add_argument("--lang", default="en-US", help="Release notes BCP-47 language (default: en-US)")
    p_up.add_argument("--draft", action="store_true", help="Create a draft release instead of starting rollout")
    p_up.set_defaults(func=cmd_upload)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
