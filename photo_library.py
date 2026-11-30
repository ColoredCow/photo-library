#!/usr/bin/env python3
"""Find a company's real photos in Google Drive and Google Chat and sort them with Gemini.

Run from this folder:
    python3 photo_library.py scan      # list every image in the sources (metadata only)
    python3 photo_library.py tag       # shrink each new image, ask Gemini what it shows
    python3 photo_library.py gallery   # write gallery.html to browse and filter
    python3 photo_library.py run       # all three, in order
    python3 photo_library.py export    # write catalog.csv

Common flags: --config config.json   --limit 20 (try on a few first)

Nothing here moves, copies or shares anything in Drive or Chat. Originals stay where
they are; the library keeps a 1600px copy for browsing and a link back to the original.
The library folder (images, catalog.db, gallery.html) lives outside the repo, because it
holds photos of people and is far too large for git. See README.md for setup.
"""
import argparse
import csv
import datetime as dt
import hashlib
import html
import io
import json
import os
import pathlib
import sqlite3
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
CHAT_SCOPES = [
    "https://www.googleapis.com/auth/chat.spaces.readonly",
    "https://www.googleapis.com/auth/chat.messages.readonly",
]

RAW_TYPES = ("nef", "cr2", "cr3", "arw", "dng", "raf", "orf", "rw2")

# Everything about one company lives in its brand file (see brand.example.json): who it is, the
# photo categories, its locations, the content pillars, stories, audiences, surfaces, guardrails and
# the standard buyer-facing images must meet. The script holds only method. load_brand() fills
# these from the file named by "brand_file" in the config.
BRAND = CATEGORIES = GLOBAL = TAG_SCHEMA = PROMPT = None
ISSUES = []
BLOCKING_FLAGS = CALL_FLAGS = set()
CALL_LABEL = "needs a decision"


def _keys(section):
    return [k for k in BRAND[section] if not k.startswith("_")]


def _lines(section):
    return "\n".join(f"  - {k}: {v}" for k, v in BRAND[section].items() if not k.startswith("_"))


def load_brand(path):
    global BRAND, CATEGORIES, GLOBAL, ISSUES, BLOCKING_FLAGS, CALL_FLAGS, CALL_LABEL, TAG_SCHEMA, PROMPT
    path = pathlib.Path(os.path.expanduser(str(path)))
    if not path.is_absolute():
        path = HERE / path
    if not path.exists():
        sys.exit(f"No brand file at {path}. Copy brand.example.json, describe your company in it, "
                 f"and point \"brand_file\" in the config at it.")
    BRAND = json.loads(path.read_text())
    company = BRAND["company"]
    CATEGORIES = {k: v for k, v in BRAND["categories"].items() if not k.startswith("_")}
    GLOBAL = BRAND["global_standard"]
    ISSUES = list(GLOBAL["issues"])
    # Flags that keep a photo out as is, and flags that only need someone's decision before outward use.
    BLOCKING_FLAGS = set(BRAND.get("blocking_flags", []))
    CALL_FLAGS = set(BRAND.get("call_flags", []))
    CALL_LABEL = BRAND.get("call_label", CALL_LABEL)
    locations = [k for k in BRAND.get("locations", {}) if not k.startswith("_")] + ["other", "unknown"]

    TAG_SCHEMA = {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": list(CATEGORIES)},
            "description": {"type": "string"},
            "alt_text": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "people_count": {"type": "integer"},
            "faces_identifiable": {"type": "boolean"},
            "setting": {"type": "string", "enum": ["indoor", "outdoor", "mixed", "unknown"]},
            "likely_location": {"type": "string", "enum": locations},
            "pillars": {"type": "array", "items": {"type": "string", "enum": _keys("pillars")}},
            "stories": {"type": "array", "items": {"type": "string", "enum": _keys("stories")}},
            "audiences": {"type": "array", "items": {"type": "string", "enum": _keys("audiences")}},
            "surfaces": {"type": "array", "items": {"type": "string", "enum": _keys("surfaces")}},
            "flags": {"type": "array", "items": {"type": "string", "enum": _keys("guardrails")}},
            "flag_reason": {"type": "string"},
            "story_hook": {"type": "string"},
            "brand_fit": {"type": "integer"},
            "brand_fit_reason": {"type": "string"},
            "quality": {"type": "integer"},
            "authenticity": {"type": "integer"},
            "global_read": {"type": "integer"},
            "global_issues": {"type": "array", "items": {"type": "string", "enum": ISSUES}},
            "reshoot": {"type": "string"},
            "setting_fixes": {"type": "array", "items": {"type": "string"}},
            "crop_rescue": {"type": "string"},
        },
        "required": [
            "category", "description", "alt_text", "tags", "people_count", "faces_identifiable",
            "setting", "likely_location", "pillars", "stories", "audiences", "surfaces", "flags",
            "flag_reason", "story_hook", "brand_fit", "brand_fit_reason", "quality", "authenticity",
            "global_read", "global_issues", "reshoot", "setting_fixes", "crop_rescue",
        ],
    }

    call_rule = "".join(f"\n- {line}" for line in BRAND.get("extra_rules", []))
    PROMPT = (f"""You are sorting {company}'s own photos so its content can carry real images instead of stock.

Who {company} is:
""" + BRAND["brief"] + """

Where the file was found (folder or chat names often say the event, place and date; may be noise):
{context}

Describe only what you can see. Never guess names, never invent an event the image and context
do not show, and leave a list empty rather than stretch a tag to fit.

Fill every field:
- category: the single best fit from: {categories}
- description: one or two plain sentences on what is in the photo.
- alt_text: under 125 characters, for a screen reader on a public page.
- tags: 3-10 short lowercase tags (objects, activity, mood, season, festival if obvious).
- people_count; faces_identifiable (true if anyone's face could be recognised).
- likely_location: only if the image or context makes it clear; else unknown. The places:
""" + _lines("locations") + f"""
- pillars: the content pillars this photo could truthfully illustrate (zero to three):
""" .replace("{company}", company) + _lines("pillars") + f"""
- stories: the {company} stories it could sit beside (zero to three):
""" + _lines("stories") + """
- audiences: who it would speak to:
""" + _lines("audiences") + """
- surfaces: where it could go as is (use "none" alone if nowhere):
""" + _lines("surfaces") + """
- flags: every guardrail that applies (empty if none), and flag_reason saying why in one line:
""" + _lines("guardrails") + """
- story_hook: one plain line naming the moment this photo shows, that a piece could open with.
  Only what the image and context show: no "we", no reasons, nothing about before or after
  (not "a break from work", not "celebrating a milestone" unless a cake or banner says so). Empty if none.""" + call_rule + f"""
- brand_fit: 1-5, how well it shows the {company} described above (real people doing real work or
  living in the place, with judgment visible). 5 = could open the homepage; 1 = says nothing about them.
  brand_fit_reason: one line.
- quality: 1-5, technical quality (focus, light, framing, resolution) for a web page.
- authenticity: 1-5, how real and unstaged it feels (5 = a genuine moment, 1 = stock-like or posed).

The buyer standard:
""" + GLOBAL["rule"] + """
- global_read: 1-5, how this reads to that buyer (5 = could sit on a top studio's site in the buyer's
  market; 1 = reads as stereotype or below that standard).
- global_issues: every issue in the setting that pulls it down, from:
""" + "\n".join(f"  - {k}: {v}" for k, v in GLOBAL["issues"].items()) + """
- reshoot: """ + GLOBAL["reshoot_guide"] + """ Two to four sentences.
- setting_fixes: the physical fixes to the space or props this photo reveals (e.g. "hide the
  extension board under the desk", "replace the plastic chairs in the meeting room"). Empty if none.
- crop_rescue: if a crop, straightening or light edit of THIS photo would reach world-class, say
  exactly how; empty if it cannot be rescued.
""")


# ---------------------------------------------------------------- config and storage

def load_config(path):
    cfg = json.loads(pathlib.Path(path).read_text())
    cfg.setdefault("library_dir", "~/Photo-Library")
    cfg.setdefault("gemini_model", ["gemini-3.5-flash", "gemini-flash-lite-latest", "gemini-3.1-flash-lite"])
    cfg.setdefault("min_side_px", 500)
    cfg.setdefault("since", "2018-01-01")
    cfg["library_dir"] = pathlib.Path(os.path.expanduser(cfg["library_dir"]))
    cfg["library_dir"].mkdir(parents=True, exist_ok=True)
    return cfg


def open_db(cfg):
    db = sqlite3.connect(cfg["library_dir"] / "catalog.db")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS photos (
        id TEXT PRIMARY KEY, source TEXT, account TEXT, file_id TEXT, name TEXT, mime TEXT,
        link TEXT, created TEXT, place TEXT, md5 TEXT, width INTEGER, height INTEGER,
        chat_resource TEXT, status TEXT DEFAULT 'new', duplicate_of TEXT, local_path TEXT,
        category TEXT, usable INTEGER, sensitive INTEGER, faces INTEGER, quality INTEGER,
        authenticity INTEGER, description TEXT, alt_text TEXT, tags TEXT, result TEXT,
        model TEXT, error TEXT, tagged_at TEXT, ahash TEXT)""")
    have = {r[1] for r in db.execute("PRAGMA table_info(photos)")}
    for col in ("pillars", "stories", "audiences", "surfaces", "flags", "brand_fit INTEGER", "story_hook", "folder",
                "global_read INTEGER", "global_issues", "reshoot", "setting_fixes", "crop_rescue",
                "decision", "note", "note_at"):
        if col.split()[0] not in have:
            db.execute(f"ALTER TABLE photos ADD COLUMN {col}")
    return db


def upsert(db, row):
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    updates = ", ".join(f"{k}=excluded.{k}" for k in row if k != "id")
    db.execute(f"INSERT INTO photos ({cols}) VALUES ({marks}) ON CONFLICT(id) DO UPDATE SET {updates}",
               list(row.values()))


# ---------------------------------------------------------------- Google auth

def credentials(cfg, scopes, user=None):
    """OAuth as yourself, or a service account acting as `user` (domain-wide delegation)."""
    auth = cfg.get("auth", {})
    if auth.get("mode") == "service_account":
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(
            os.path.expanduser(auth["service_account_file"]), scopes=scopes)
        return creds.with_subject(user) if user else creds

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    all_scopes = DRIVE_SCOPES + CHAT_SCOPES
    token = cfg["library_dir"] / "oauth_token.json"
    creds = Credentials.from_authorized_user_file(str(token), all_scopes) if token.exists() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file(
            os.path.expanduser(auth.get("oauth_client_file", "client_secret.json")), all_scopes)
        creds = flow.run_local_server(port=0)
    token.write_text(creds.to_json())
    token.chmod(0o600)
    return creds


def service(cfg, name, version, scopes, user=None):
    from googleapiclient.discovery import build
    return build(name, version, credentials=credentials(cfg, scopes, user), cache_discovery=False)


def accounts(cfg):
    """Who we read as. OAuth mode: just you. Service-account mode: each opted-in person."""
    if cfg.get("auth", {}).get("mode") == "service_account":
        return cfg.get("users", [])
    return [cfg.get("auth", {}).get("me", "me")]


def acting_user(cfg, account):
    return account if cfg.get("auth", {}).get("mode") == "service_account" else None


def run(req, tries=4):
    """Execute a Google API request, retrying the temporary failures (429, 500, 502, 503, 504)."""
    from googleapiclient.errors import HttpError
    for attempt in range(tries):
        try:
            return req.execute()
        except HttpError as e:
            if e.resp.status not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise
            time.sleep(5 * (attempt + 1))


# ---------------------------------------------------------------- scan

def scan_drive(cfg, db, limit):
    found = 0
    dcfg = cfg.get("drive", {})
    if not dcfg.get("enabled", True):
        return 0
    since = cfg["since"] + "T00:00:00"
    base_q = f"mimeType contains 'image/' and trashed = false and createdTime > '{since}'"
    for account in accounts(cfg):
        drive = service(cfg, "drive", "v3", DRIVE_SCOPES, acting_user(cfg, account))
        targets = []
        for folder in dcfg.get("folder_ids", []):
            targets.append(("folder", folder))
        for sd in dcfg.get("shared_drive_ids", []):
            targets.append(("shared", sd))
        if dcfg.get("my_drive", True):
            targets.append(("mine", None))
        for kind, ref in targets:
            if kind == "folder":
                folders = all_subfolders(drive, ref, set(dcfg.get("exclude_folder_ids", [])))
                queries = [(f"{base_q} and '{fid}' in parents", {}, path) for fid, path in folders]
            elif kind == "shared":
                queries = [(base_q, {"corpora": "drive", "driveId": ref}, None)]
            else:
                queries = [(base_q + " and 'me' in owners", {"corpora": "user"}, None)]
            for q, extra, path in queries:
                for f in drive_pages(drive, q, extra):
                    meta = f.get("imageMediaMetadata", {})
                    w, h = meta.get("width") or 0, meta.get("height") or 0
                    if w and h and min(w, h) < cfg["min_side_px"]:
                        continue
                    mime = (f.get("mimeType") or "").lower()
                    if "svg" in mime or any(r in mime for r in RAW_TYPES):
                        continue  # drawings and camera raw files; the JPEG beside a raw file is kept
                    row_id = "drive:" + f["id"]
                    if db.execute("SELECT 1 FROM photos WHERE id=?", (row_id,)).fetchone():
                        if path:
                            db.execute("UPDATE photos SET folder=? WHERE id=? AND folder IS NULL", (path, row_id))
                        continue
                    upsert(db, {
                        "id": row_id, "source": "drive", "account": account, "file_id": f["id"],
                        "name": f.get("name"), "mime": f.get("mimeType"), "link": f.get("webViewLink"),
                        "created": meta.get("time") or f.get("createdTime"),
                        "place": kind if kind != "folder" else "folder:" + ref,
                        "md5": f.get("md5Checksum"), "width": w, "height": h, "folder": path,
                    })
                    found += 1
                    if limit and found >= limit:
                        db.commit()
                        return found
        db.commit()
    return found


def drive_pages(drive, q, extra):
    token = None
    fields = ("nextPageToken, files(id, name, mimeType, webViewLink, createdTime, md5Checksum, "
              "imageMediaMetadata(width, height, time))")
    while True:
        resp = run(drive.files().list(q=q, fields=fields, pageSize=1000, pageToken=token,
                                  supportsAllDrives=True, includeItemsFromAllDrives=True,
                                  **extra))
        yield from resp.get("files", [])
        token = resp.get("nextPageToken")
        if not token:
            return


def all_subfolders(drive, root, skip=frozenset()):
    """Every folder under root as (id, readable path), skipping the excluded ones."""
    name = run(drive.files().get(fileId=root, fields="name", supportsAllDrives=True))["name"]
    out, todo, paths = [(root, name)], [root], {root: name}
    while todo:
        parent = todo.pop()
        q = f"'{parent}' in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        token = None
        while True:
            resp = run(drive.files().list(q=q, fields="nextPageToken, files(id, name)", pageSize=1000,
                                      pageToken=token, supportsAllDrives=True,
                                      includeItemsFromAllDrives=True))
            for f in resp.get("files", []):
                if f["id"] in skip:
                    continue
                paths[f["id"]] = paths[parent] + " / " + f["name"]
                out.append((f["id"], paths[f["id"]]))
                todo.append(f["id"])
            token = resp.get("nextPageToken")
            if not token:
                break
    return out


def scan_chat(cfg, db, limit):
    found = 0
    ccfg = cfg.get("chat", {})
    if not ccfg.get("enabled", True):
        return 0
    since = cfg["since"] + "T00:00:00Z"
    wanted = set(ccfg.get("space_ids", []))
    for account in accounts(cfg):
        chat = service(cfg, "chat", "v1", CHAT_SCOPES, acting_user(cfg, account))
        token = None
        spaces = []
        while True:
            resp = run(chat.spaces().list(pageSize=1000, pageToken=token))
            spaces += resp.get("spaces", [])
            token = resp.get("nextPageToken")
            if not token:
                break
        for sp in spaces:
            if wanted and sp["name"] not in wanted:
                continue
            if not wanted and sp.get("spaceType") == "DIRECT_MESSAGE" and not ccfg.get("include_dms", False):
                continue
            place = "chat:" + (sp.get("displayName") or sp["name"])
            token = None
            while True:
                resp = run(chat.spaces().messages().list(
                    parent=sp["name"], pageSize=1000, pageToken=token,
                    filter=f'createTime > "{since}"'))
                for msg in resp.get("messages", []):
                    for att in msg.get("attachment", []):
                        ctype = (att.get("contentType") or "").lower()
                        types = ccfg.get("image_types")  # e.g. photos only, to skip PNG screenshots
                        if not ctype.startswith("image/") or (types and ctype not in types):
                            continue
                        drive_ref = att.get("driveDataRef", {}).get("driveFileId")
                        row_id = ("drive:" + drive_ref) if drive_ref else ("chat:" + att["name"])
                        if db.execute("SELECT 1 FROM photos WHERE id=?", (row_id,)).fetchone():
                            continue
                        upsert(db, {
                            "id": row_id, "source": "drive" if drive_ref else "chat",
                            "account": account, "file_id": drive_ref, "name": att.get("contentName"),
                            "mime": att.get("contentType"), "created": msg.get("createTime"),
                            "place": place,
                            "chat_resource": att.get("attachmentDataRef", {}).get("resourceName"),
                            "link": msg.get("thread", {}).get("name"),
                        })
                        found += 1
                        if limit and found >= limit:
                            db.commit()
                            return found
                token = resp.get("nextPageToken")
                if not token:
                    break
            db.commit()
    return found


def cmd_scan(cfg, args):
    db = open_db(cfg)
    n = scan_drive(cfg, db, args.limit)
    remaining = (args.limit - n) if args.limit else 0
    if not args.limit or remaining > 0:
        n += scan_chat(cfg, db, remaining)
    total = db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
    print(f"scan: {n} new images listed, {total} in the catalog")


# ---------------------------------------------------------------- tag

def fetch_bytes(cfg, row, cache):
    from googleapiclient.http import MediaIoBaseDownload
    user = acting_user(cfg, row["account"])
    if row["source"] == "drive":
        key = ("drive", user)
        cache.setdefault(key, service(cfg, "drive", "v3", DRIVE_SCOPES, user))
        req = cache[key].files().get_media(fileId=row["file_id"], supportsAllDrives=True)
    else:
        key = ("chat", user)
        cache.setdefault(key, service(cfg, "chat", "v1", CHAT_SCOPES, user))
        req = cache[key].media().download_media(resourceName=row["chat_resource"])
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, req)
    done = False
    while not done:
        _, done = dl.next_chunk()
    return buf.getvalue()


def shrink(data, side):
    from PIL import Image, ImageOps
    try:
        import pillow_heif  # phone photos arrive as HEIC
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    img.thumbnail((side, side))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue(), w, h, average_hash(img)


def average_hash(img):
    """256-bit difference hash: equal only for the same picture re-saved or resized.
    Returns None for near-flat images, whose hash would match every other flat image."""
    small = list(img.convert("L").resize((17, 16)).getdata())
    bits = "".join("1" if small[r * 17 + c] > small[r * 17 + c + 1] else "0"
                   for r in range(16) for c in range(16))
    ones = bits.count("1")
    return bits if 16 < ones < 240 else None


class DailyQuota(Exception):
    """The free tier's daily request limit is used up; the rest waits for tomorrow's run."""


SPENT = set()  # models whose free daily limit ran out during this run


def is_daily_limit(msg):
    """Google names the quota it enforced; only a per-day quota id means the day is over."""
    import re
    ids = re.findall(r"quotaId['\"]?:\s*['\"]([^'\"]+)", msg)
    return any("PerDay" in i for i in ids) if ids else False


def ask_gemini(client, models, jpeg, context):
    """Try each model in order. A busy or slow model (503, 504) or one whose daily limit is
    spent hands over to the next one. DailyQuota is raised only when every model is spent."""
    from google.genai import types
    prompt = PROMPT.format(context=context,
                           categories="; ".join(f"{k} ({v})" for k, v in CATEGORIES.items()))
    models = [models] if isinstance(models, str) else list(models)
    last = None
    for model in models:
        if model in SPENT:
            continue
        for attempt in range(3):
            try:
                resp = client.models.generate_content(
                    model=model,
                    contents=[types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"), prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json", response_schema=TAG_SCHEMA,
                        temperature=0.2),
                )
                out = json.loads(resp.text)
                out["_model"] = getattr(resp, "model_version", None) or model
                return out
            except Exception as e:
                msg, last = str(e), e
                if is_daily_limit(msg):
                    print(f"  {model}: free daily limit reached. Google said: {msg[:600]}")
                    SPENT.add(model)
                    break
                if any(c in msg[:40] for c in ("400", "401", "403")):
                    raise  # a bad request or key: no model will do better
                if any(c in msg[:40] for c in ("404", "503", "504", "UNAVAILABLE", "DEADLINE")) or "timed out" in msg.lower():
                    print(f"  {model} unavailable ({msg[:60]}); trying the next model")
                    break
                wait = 30 * (attempt + 1) if ("429" in msg or "RESOURCE_EXHAUSTED" in msg) else 5 * (attempt + 1)
                print(f"  {model} retry {attempt + 1} in {wait}s: {msg[:100]}")
                time.sleep(wait)
    if all(m in SPENT for m in models):
        raise DailyQuota("every model's free daily limit is used up")
    raise last


def cmd_tag(cfg, args):
    from google import genai
    key_file = pathlib.Path(os.path.expanduser(cfg.get("gemini_key_file", "~/.config/photo-library/gemini_key")))
    if not os.environ.get("GEMINI_API_KEY") and key_file.exists():
        os.environ["GEMINI_API_KEY"] = key_file.read_text().strip()
    if not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_GENAI_USE_VERTEXAI"):
        sys.exit(f"No Gemini key: put a billed key in {key_file} or set GEMINI_API_KEY (see README, 'Privacy').")
    from google.genai import types as gtypes
    client = genai.Client(http_options=gtypes.HttpOptions(timeout=90000))  # never hang on a call
    db = open_db(cfg)
    last = cfg.get("tag_last", [])  # places tagged only after everything else, e.g. a busy chat
    marks = ", ".join("?" for _ in last) or "''"
    order = "RANDOM()" if args.sample else f"(place IN ({marks})), created DESC"
    q = (f"SELECT * FROM photos WHERE status IN ('new', 'error') AND coalesce(decision, '') != 'reject' "
         f"ORDER BY {order}")
    rows = db.execute(q + (f" LIMIT {int(args.limit)}" if args.limit else ""),
                      [] if args.sample else last).fetchall()
    seen_hashes = {r["md5"]: r["id"] for r in db.execute(
        "SELECT id, md5 FROM photos WHERE status='tagged' AND md5 IS NOT NULL")}
    cache, done, failed = {}, 0, 0
    for row in rows:
        try:
            if row["md5"] and row["md5"] in seen_hashes and seen_hashes[row["md5"]] != row["id"]:
                upsert(db, {"id": row["id"], "status": "duplicate", "duplicate_of": seen_hashes[row["md5"]]})
                db.commit()
                continue
            data = fetch_bytes(cfg, row, cache)
            jpeg, w, h, ahash = shrink(data, 1600)
            if min(w, h) < cfg["min_side_px"]:
                upsert(db, {"id": row["id"], "status": "skipped", "error": "too small", "width": w, "height": h})
                db.commit()
                continue
            md5 = row["md5"] or hashlib.md5(data).hexdigest()
            dup = db.execute("SELECT id FROM photos WHERE status='tagged' AND (md5=? OR (ahash IS NOT NULL AND ahash=?))",
                             (md5, ahash)).fetchone()
            if dup:
                upsert(db, {"id": row["id"], "status": "duplicate", "duplicate_of": dup["id"], "md5": md5})
                db.commit()
                continue
            where = row["folder"] or row["place"]
            context = f"file name: {row['name']}; found in: {where}; date: {row['created']}"
            result = ask_gemini(client, cfg["gemini_model"], shrink(data, 768)[0], context)
            time.sleep(cfg.get("gemini_pause_seconds", 7))  # free tier allows ~10 requests a minute
            folder = cfg["library_dir"] / "images" / result["category"]
            folder.mkdir(parents=True, exist_ok=True)
            safe = "".join(c if c.isalnum() else "-" for c in row["id"])[-60:]
            path = folder / f"{(row['created'] or '')[:10]}_{safe}.jpg"
            path.write_bytes(jpeg)
            if row["local_path"] and row["local_path"] != str(path):
                pathlib.Path(row["local_path"]).unlink(missing_ok=True)  # re-tagged into a new category
            flags = set(result["flags"])
            surfaces = [x for x in result["surfaces"] if x != "none"]
            if result["global_read"] < GLOBAL["buyer_min_global_read"]:  # buyers see only world-class images
                surfaces = [x for x in surfaces if x not in GLOBAL["buyer_surfaces"]]
            usable = int(bool(surfaces) and not (flags & BLOCKING_FLAGS))
            upsert(db, {
                "id": row["id"], "status": "tagged", "md5": md5, "width": w, "height": h,
                "local_path": str(path), "category": result["category"], "usable": usable,
                "sensitive": int(bool(flags & BLOCKING_FLAGS)), "faces": int(result["faces_identifiable"]),
                "quality": result["quality"], "authenticity": result["authenticity"],
                "description": result["description"], "alt_text": result["alt_text"],
                "tags": ", ".join(result["tags"]), "result": json.dumps(result),
                "pillars": ", ".join(result["pillars"]), "stories": ", ".join(result["stories"]),
                "audiences": ", ".join(result["audiences"]), "surfaces": ", ".join(surfaces),
                "flags": ", ".join(sorted(flags)), "brand_fit": result["brand_fit"],
                "story_hook": result["story_hook"], "global_read": result["global_read"],
                "global_issues": ", ".join(result["global_issues"]), "reshoot": result["reshoot"],
                "setting_fixes": " | ".join(result["setting_fixes"]), "crop_rescue": result["crop_rescue"],
                "model": result.get("_model"), "ahash": ahash, "error": None,
                "tagged_at": dt.datetime.now().isoformat(timespec="seconds"),
            })
            seen_hashes[md5] = row["id"]
            done += 1
        except DailyQuota:
            print("  Gemini's free daily limit is used up. The rest stay waiting; run `tag` again tomorrow.")
            break
        except Exception as e:
            upsert(db, {"id": row["id"], "status": "error", "error": str(e)[:500]})
            failed += 1
        db.commit()
        if (done + failed) % 25 == 0:
            print(f"  {done} tagged, {failed} failed of {len(rows)}")
    print(f"tag: {done} tagged, {failed} failed, of {len(rows)} waiting")


# ---------------------------------------------------------------- gallery and export

def render_page(db, lib):
    """The library page. Opened from the local app it can keep, reject and take notes; opened
    as a file it is read-only."""
    # Also shows photos tagged under an earlier version of the tags and waiting to be re-tagged,
    # marked as such, so a change to the tags never hides photos already seen.
    rows = db.execute("SELECT * FROM photos WHERE status='tagged' OR (status='new' AND category IS NOT NULL "
                      "AND local_path IS NOT NULL AND local_path != '') "
                      "ORDER BY (decision='keep') DESC, (status='tagged') DESC, usable DESC, global_read DESC, brand_fit DESC, "
                      "authenticity DESC").fetchall()
    esc = lambda x: html.escape(str(x) if x is not None else "")
    cards = []
    for r in rows:
        rel = os.path.relpath(r["local_path"], lib)
        pending = r["status"] != "tagged"
        flags = [f for f in (r["flags"] or "").split(", ") if f]
        notes = []
        if r["faces"]:
            notes.append("faces: ask consent")
        if set(flags) & CALL_FLAGS:
            notes.append(CALL_LABEL + ": " + ", ".join(sorted(set(flags) & CALL_FLAGS)))
        if set(flags) & BLOCKING_FLAGS:
            notes.append("held: " + ", ".join(sorted(set(flags) & BLOCKING_FLAGS)))
        link = r["link"] if r["source"] == "drive" else ""
        data = {k: (r[k] or "") for k in ("category", "pillars", "stories", "audiences", "surfaces")}
        text = " ".join(str(r[k] or "") for k in ("description", "tags", "folder", "place", "story_hook",
                                                   "note", "global_issues", "reshoot")).lower()
        attrs = " ".join(f'data-{k}="{esc(v)}"' for k, v in data.items())
        advice = ""
        if r["reshoot"] or r["setting_fixes"] or r["crop_rescue"]:
            advice = ('<details><summary>How to make it world-class</summary>'
                      + (f'<p><b>Reshoot:</b> {esc(r["reshoot"])}</p>' if r["reshoot"] else "")
                      + (f'<p><b>Fix the space:</b> {esc(r["setting_fixes"])}</p>' if r["setting_fixes"] else "")
                      + (f'<p><b>Rescue this one:</b> {esc(r["crop_rescue"])}</p>' if r["crop_rescue"] else "")
                      + "</details>")
        cards.append(
            f'<figure id="{esc(r["id"])}" {attrs} data-usable="{r["usable"]}" data-fit="{r["brand_fit"] or 0}" '
            f'data-global="{r["global_read"] or 0}" data-call="{int(bool(set(flags) & CALL_FLAGS))}" '
            f'data-pending="{int(pending)}" data-decision="{esc(r["decision"])}" data-hasnote="{int(bool(r["note"]))}" data-text="{esc(text)}">'
            f'<a href="{esc(link or rel)}" target="_blank"><img loading="lazy" src="{esc(rel)}" alt="{esc(r["alt_text"])}"></a>'
            f'<figcaption><div class="act"><button data-d="keep" title="Keep">★ Keep</button>'
            f'<button data-d="reject" title="Reject: hide from the library">✕ Reject</button>'
            f'<button data-d="" class="restore" title="Undo">Undo</button></div>'
            f'<b>fit {r["brand_fit"] or "-"} · world {r["global_read"] or "-"}</b> · q{r["quality"]} a{r["authenticity"]} · {(r["created"] or "")[:10]}'
            + ('<p class="pending">Earlier tags: waiting to be re-tagged with the brand and world-class read</p>' if pending else "")
            + (f'<p class="hook">{esc(r["story_hook"])}</p>' if r["story_hook"] else "")
            + f'<p>{esc(r["description"])}</p>'
            f'<p class="tags">{esc(r["pillars"])}{" · " if r["pillars"] and r["stories"] else ""}{esc(r["stories"])}</p>'
            f'<p class="tags">for {esc(r["audiences"]) or "-"} · on {esc(r["surfaces"]) or "-"}</p>'
            + (f'<p class="tags">setting: {esc(r["global_issues"])}</p>' if r["global_issues"] else "")
            + advice
            + f'<small>{esc(r["folder"] or r["place"])}</small>'
            + (f'<br><em>{esc(" · ".join(notes))}</em>' if notes else "")
            + f'<textarea placeholder="Your note on this image: what it is for, what to change…">{esc(r["note"])}</textarea>'
            f'<span class="saved"></span></figcaption></figure>')

    def select(name, keys):
        opts = "".join(f'<option value="{k}">{k}</option>' for k in keys)
        return f'<select data-f="{name}"><option value="">all {name}</option>{opts}</select>'

    def num(id_, label, default):
        opts = "".join(f'<option{" selected" if i == default else ""}>{i}</option>' for i in range(1, 6))
        return f'<label>{label} ≥ <select id="{id_}">{opts}</select></label>'

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Photo Library</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>:root{{--bg:#fafafa;--card:#fff;--line:#ddd;--ink:#222;--soft:#555;--warn:#a33;--ok:#1d6b3a}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161616;--card:#222;--line:#333;--ink:#ddd;--soft:#aaa;--warn:#e88;--ok:#7c7}}}}
body{{font:14px system-ui;margin:16px;background:var(--bg);color:var(--ink)}}
.bar{{position:sticky;top:0;background:var(--bg);padding:8px 0;display:flex;gap:8px;flex-wrap:wrap;align-items:center;z-index:1}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px}}
figure{{margin:0;background:var(--card);border:1px solid var(--line);border-radius:6px;overflow:hidden}}
figure[data-decision=keep]{{outline:2px solid var(--ok)}}figure[data-decision=reject]{{opacity:.45}}
img{{width:100%;aspect-ratio:4/3;object-fit:cover;display:block}}figcaption{{padding:8px;line-height:1.4}}
figcaption p{{margin:4px 0}}.hook{{font-style:italic}}.pending{{font-size:12px;color:var(--warn)}}.tags{{color:var(--soft);font-size:12px}}em{{color:var(--warn)}}
details{{margin:6px 0;font-size:13px}}summary{{cursor:pointer;color:var(--soft)}}
textarea{{width:100%;box-sizing:border-box;margin-top:6px;min-height:44px;font:13px system-ui;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:4px}}
.act{{display:flex;gap:6px;margin-bottom:6px}}.act button{{font-size:12px;cursor:pointer}}.saved{{font-size:11px;color:var(--ok)}}
body.readonly .act,body.readonly textarea:placeholder-shown{{display:none}}</style></head><body>
<div class="bar">{select("pillars", _keys("pillars"))}{select("stories", _keys("stories"))}{select("audiences", _keys("audiences"))}{select("surfaces", _keys("surfaces"))}{select("category", list(CATEGORIES))}
{num("fit", "fit", 1)}{num("world", "world", 1)}
<label><input type="checkbox" id="usable"> usable only</label>
<label><input type="checkbox" id="nocall"> skip {esc(CALL_LABEL)}</label>
<select id="show"><option value="active">not rejected</option><option value="keep">kept</option><option value="reject">rejected</option><option value="note">with a note</option><option value="all">all</option></select>
<input id="q" placeholder="search" size="18"><span id="n"></span></div>
<div class="grid">{''.join(cards)}</div>
<p style="text-align:center"><button id="more" style="font-size:14px;padding:8px 16px;cursor:pointer"></button></p>
<script>
const live=location.protocol.startsWith('http'); if(!live) document.body.classList.add('readonly');
const sel=[...document.querySelectorAll('select[data-f]')];
const PAGE=60;let limit=PAGE;
const f=()=>{{let t=q.value.toLowerCase(),n=0;
document.querySelectorAll('figure').forEach(e=>{{const d=e.dataset;
let s=sel.every(x=>!x.value||(d[x.dataset.f]||'').split(', ').includes(x.value))
&&(+d.fit>=+fit.value||(d.pending=='1'&&fit.value=='1'))&&(+d.global>=+world.value||(d.pending=='1'&&world.value=='1'))&&(!usable.checked||d.usable=='1')&&(!nocall.checked||d.call=='0')
&&(show.value=='all'||(show.value=='active'&&d.decision!='reject')||(show.value=='note'&&d.hasnote=='1')||d.decision==show.value)
&&(!t||d.text.includes(t));e.style.display=(s&&n<limit)?'':'none';n+=s}});
document.getElementById('n').textContent=Math.min(n,limit)+' of '+n+' photos';
more.style.display=n>limit?'':'none';more.textContent='Show '+Math.min(PAGE,n-limit)+' more'}};
[...sel,fit,world,usable,nocall,show,q].forEach(e=>e.oninput=()=>{{limit=PAGE;f()}});
more.onclick=()=>{{limit+=PAGE;f()}};f();
const post=(path,body)=>fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}}).then(r=>{{if(!r.ok)throw r;return r}});
document.querySelectorAll('figure').forEach(e=>{{
 e.querySelectorAll('.act button').forEach(b=>b.onclick=()=>post('/api/decide',{{id:e.id,decision:b.dataset.d}}).then(()=>{{e.dataset.decision=b.dataset.d;f()}}).catch(()=>alert('Not saved: is the app running?')));
 const ta=e.querySelector('textarea'),ok=e.querySelector('.saved');
 ta.onchange=()=>post('/api/note',{{id:e.id,note:ta.value}}).then(()=>{{e.dataset.hasnote=ta.value.trim()?'1':'0';ok.textContent='saved';setTimeout(()=>ok.textContent='',1500)}}).catch(()=>ok.textContent='not saved');
}});
</script></body></html>"""


def cmd_gallery(cfg, args):
    db = open_db(cfg)
    out = cfg["library_dir"] / "gallery.html"
    out.write_text(render_page(db, cfg["library_dir"]))
    n = db.execute("SELECT COUNT(*) FROM photos WHERE status='tagged'").fetchone()[0]
    print(f"gallery: {n} photos -> {out} (read-only copy; the app is `serve`)")


def cmd_serve(cfg, args):
    """The library as a local app: browse, keep, reject and note. Listens on this Mac only."""
    import http.server
    lib = cfg["library_dir"].resolve()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                return self._send(200, render_page(open_db(cfg), lib))
            from urllib.parse import unquote
            target = (lib / unquote(path.lstrip("/"))).resolve()
            if lib not in target.parents or not target.is_file() or target.suffix.lower() != ".jpg":
                return self._send(404, "not found", "text/plain")
            return self._send(200, target.read_bytes(), "image/jpeg")

        def do_POST(self):
            host = (self.headers.get("Host") or "").split(":")[0]
            if host not in ("127.0.0.1", "localhost"):
                return self._send(403, "forbidden", "text/plain")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                db = open_db(cfg)
                if not db.execute("SELECT 1 FROM photos WHERE id=?", (body.get("id"),)).fetchone():
                    return self._send(404, "no such photo", "text/plain")
                now = dt.datetime.now().isoformat(timespec="seconds")
                if self.path == "/api/decide" and body.get("decision") in ("keep", "reject", ""):
                    db.execute("UPDATE photos SET decision=? WHERE id=?", (body["decision"] or None, body["id"]))
                elif self.path == "/api/note":
                    note = (body.get("note") or "").strip()[:4000]
                    db.execute("UPDATE photos SET note=?, note_at=? WHERE id=?", (note or None, now if note else None, body["id"]))
                else:
                    return self._send(400, "bad request", "text/plain")
                db.commit()
                return self._send(200, '{"ok":true}', "application/json")
            except Exception as e:
                return self._send(500, str(e)[:200], "text/plain")

    port = int(cfg.get("serve_port", 8765))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Photo library app: http://localhost:{port}  (Ctrl-C to stop)")
    srv.serve_forever()


def cmd_notes(cfg, args):
    """Every photo with a note or a decision, for reading a note beside its image."""
    db = open_db(cfg)
    for r in db.execute("SELECT * FROM photos WHERE note IS NOT NULL OR decision IS NOT NULL ORDER BY note_at DESC"):
        print(f"--- {r['id']}  [{r['decision'] or 'no decision'}]")
        print(f"image: {r['local_path']}\nfrom: {r['folder'] or r['place']}  ({(r['created'] or '')[:10]})")
        print(f"gemini: {r['description']}\nhook: {r['story_hook']}\nnote ({r['note_at']}): {r['note']}\n")


def cmd_export(cfg, args):
    db = open_db(cfg)
    cols = ["id", "category", "usable", "brand_fit", "pillars", "stories", "audiences", "surfaces",
            "flags", "faces", "quality", "authenticity", "global_read", "global_issues", "reshoot",
            "setting_fixes", "crop_rescue", "decision", "note", "story_hook", "created", "folder", "place",
            "account", "description", "alt_text", "tags", "link", "local_path", "status"]
    out = cfg["library_dir"] / "catalog.csv"
    with out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in db.execute(f"SELECT {', '.join(cols)} FROM photos ORDER BY created DESC"):
            w.writerow(list(r))
    counts = db.execute("SELECT status, COUNT(*) FROM photos GROUP BY status").fetchall()
    print(f"export: {out}  ({', '.join(f'{s} {n}' for s, n in counts)})")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["scan", "tag", "gallery", "export", "run", "serve", "notes"])
    p.add_argument("--config", default=str(HERE / "config.json"))
    p.add_argument("--limit", type=int, default=0, help="stop after this many images (for a trial)")
    p.add_argument("--sample", action="store_true", help="tag a random spread instead of the usual order")
    args = p.parse_args()
    cfg = load_config(args.config)
    load_brand(cfg.get("brand_file", "brand.json"))
    steps = {"scan": [cmd_scan], "tag": [cmd_tag], "gallery": [cmd_gallery], "export": [cmd_export],
             "run": [cmd_scan, cmd_tag, cmd_gallery, cmd_export], "serve": [cmd_serve],
             "notes": [cmd_notes]}[args.command]
    for step in steps:
        step(cfg, args)


if __name__ == "__main__":
    main()
