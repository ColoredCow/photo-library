#!/usr/bin/env python3
"""Find a company's real photos in Google Drive and Google Chat and sort them with Gemini.

Run from this folder:
    python3 photo_library.py scan      # list every image in the sources (metadata only)
    python3 photo_library.py tag       # shrink each new image, ask Gemini what it shows
    python3 photo_library.py gallery   # write gallery.html to browse and filter
    python3 photo_library.py run       # all three, in order
    python3 photo_library.py export    # write catalog.csv
    python3 photo_library.py similar   # group exact copies and near-identical shots
    python3 photo_library.py faces     # opt-in: find faces, so you can name each person once
    python3 photo_library.py serve     # the library as a local app, with Cleanup and Faces pages

Common flags: --config config.json   --limit 20 (try on a few first)

Nothing here moves, copies or shares anything in Drive or Chat. Originals stay where
they are; the library keeps a 1600px copy for browsing and a link back to the original.
The one exception is opt-in: with "allow_drive_trash": true in the config, the Cleanup page
offers a button to move a spare copy to Drive's bin, one click per photo, undoable there for
30 days. The first click asks Google for write access to Drive (or run `signin` beforehand).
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
DRIVE_TRASH_SCOPES = ["https://www.googleapis.com/auth/drive"]  # only with "allow_drive_trash"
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
    cfg.setdefault("similar_max_distance", 40)  # of 256 bits; above ~40 unrelated photos start to pair
    cfg.setdefault("allow_drive_trash", False)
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
                "decision", "note", "note_at", "similar_group", "owner", "can_trash INTEGER",
                "size_bytes INTEGER", "trashed_at", "manual_group", "people", "people_auto"):
        if col.split()[0] not in have:
            db.execute(f"ALTER TABLE photos ADD COLUMN {col}")
    return db


def clean_people(text):
    """Names as a person typed them, in the same order, with the spacing and commas tidied.
    Names never go to Gemini. Names the app suggests are kept apart, in people_auto (see faces.py)."""
    return ", ".join(filter(None, (" ".join(name.split()) for name in (text or "").split(","))))


def upsert(db, row):
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    updates = ", ".join(f"{k}=excluded.{k}" for k in row if k != "id")
    db.execute(f"INSERT INTO photos ({cols}) VALUES ({marks}) ON CONFLICT(id) DO UPDATE SET {updates}",
               list(row.values()))


# ---------------------------------------------------------------- Google auth

class NeedsSignIn(Exception):
    """The saved sign-in lacks a scope, and this caller cannot open a browser to ask for it."""


def credentials(cfg, scopes, user=None, interactive=True):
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
    want = DRIVE_SCOPES + CHAT_SCOPES + [s for s in scopes if s not in DRIVE_SCOPES + CHAT_SCOPES]
    token = cfg["library_dir"] / "oauth_token.json"
    granted = set(json.loads(token.read_text()).get("scopes") or []) if token.exists() else set()
    creds = None
    if set(want) <= granted:  # keep a wider earlier grant (e.g. write access) instead of narrowing it
        creds = Credentials.from_authorized_user_file(str(token), sorted(granted))
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
    if not creds or not creds.valid:
        if not interactive:
            raise NeedsSignIn("Drive write access is not granted yet. Run once in a terminal: "
                              "python3 photo_library.py signin --config <your config>")
        flow = InstalledAppFlow.from_client_secrets_file(
            os.path.expanduser(auth.get("oauth_client_file", "client_secret.json")), sorted(granted | set(want)))
        creds = flow.run_local_server(port=0, timeout_seconds=300)  # never wait forever on an unanswered page
    token.write_text(creds.to_json())
    token.chmod(0o600)
    return creds


def service(cfg, name, version, scopes, user=None, interactive=True):
    from googleapiclient.discovery import build
    return build(name, version, credentials=credentials(cfg, scopes, user, interactive), cache_discovery=False)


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

def render_page(db, lib, allow_trash=False, face_matching=False):
    """The library page. Opened from the local app it can keep, reject, take notes and names, mark
    photos as the same picture and bin Drive photos; opened as a file it is read-only."""
    # Also shows photos tagged under an earlier version of the tags and waiting to be re-tagged,
    # marked as such, so a change to the tags never hides photos already seen.
    rows = db.execute("SELECT * FROM photos WHERE trashed_at IS NULL AND (status='tagged' OR (status='new' "
                      "AND category IS NOT NULL AND local_path IS NOT NULL AND local_path != '')) "
                      "ORDER BY (decision='keep') DESC, (status='tagged') DESC, usable DESC, global_read DESC, brand_fit DESC, "
                      "authenticity DESC").fetchall()
    esc = lambda x: html.escape(str(x) if x is not None else "")
    role = {}  # where each photo stands among copies and near-identical shots
    for g in cleanup_plan(db):
        size = len(g["keep"]) + sum(1 for x in g["spares"] if not x["trashed_at"])
        for k in g["keep"]:
            role[k["id"]] = f'Kept · {size} alike · <a href="/cleanup">Cleanup</a>'
        for x in g["spares"]:
            role[x["id"]] = "Spare: a better copy is kept" + (f" ({esc(x['why_not'])})" if x["why_not"] else "")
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
            f'<figure id="{esc(r["id"])}" {attrs} data-source="{esc(r["source"])}" data-spare="{int(role.get(r["id"], "").startswith("Spare"))}" data-usable="{r["usable"]}" data-fit="{r["brand_fit"] or 0}" '
            f'data-global="{r["global_read"] or 0}" data-call="{int(bool(set(flags) & CALL_FLAGS))}" '
            f'data-pending="{int(pending)}" data-decision="{esc(r["decision"])}" data-hasnote="{int(bool(r["note"]))}" data-people="{esc(r["people"])}" data-maybe="{esc(r["people_auto"])}" data-text="{esc(text)}">'
            f'<a href="{esc(link or rel)}" target="_blank"><img loading="lazy" src="{esc(rel)}" alt="{esc(r["alt_text"])}"></a>'
            f'<figcaption><div class="act"><label class="pick" title="Select, to mark photos as the same picture">'
            f'<input type="checkbox"></label><button data-d="keep" title="Keep">★ Keep</button>'
            f'<button data-d="reject" title="Reject: hide from the library">✕ Reject</button>'
            f'<button data-d="" class="restore" title="Undo">Undo</button>'
            + (f'<button class="bin" title="Move to Drive’s bin (undo within 30 days)">Bin</button>'
               if allow_trash and r["source"] == "drive" else "")
            + '</div>'
            + (f'<p class="grp">{role[r["id"]]}</p>' if r["id"] in role else "")
            + f'<b>fit {r["brand_fit"] or "-"} · world {r["global_read"] or "-"}</b> · q{r["quality"]} a{r["authenticity"]} · {(r["created"] or "")[:10]}'
            + ('<p class="pending">Earlier tags: waiting to be re-tagged with the brand and world-class read</p>' if pending else "")
            + (f'<p class="hook">{esc(r["story_hook"])}</p>' if r["story_hook"] else "")
            + f'<p>{esc(r["description"])}</p>'
            f'<p class="tags">{esc(r["pillars"])}{" · " if r["pillars"] and r["stories"] else ""}{esc(r["stories"])}</p>'
            f'<p class="tags">for {esc(r["audiences"]) or "-"} · on {esc(r["surfaces"]) or "-"}</p>'
            + (f'<p class="tags">setting: {esc(r["global_issues"])}</p>' if r["global_issues"] else "")
            + advice
            + f'<small>{"Drive" if r["source"] == "drive" else "Chat"} · {esc(r["folder"] or r["place"])}</small>'
            + (f'<br><em>{esc(" · ".join(notes))}</em>' if notes else "")
            + f'<input class="people" aria-label="People in this photo" placeholder="People, left to right, separated by commas" value="{esc(r["people"])}">'
            + (f'<p class="maybe">Suggested: ' + " ".join(
                f'<span data-n="{esc(n)}">{esc(n)} <button data-r="right" title="Right: add to People">✓</button>'
                f'<button data-r="wrong" title="Wrong: not this person">✕</button></span>'
                for n in r["people_auto"].split(", ")) + "</p>" if r["people_auto"] else "") +
            f'<textarea placeholder="Your note on this image: what it is for, what to change…">{esc(r["note"])}</textarea>'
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
textarea{{min-height:44px}}textarea,.people{{width:100%;box-sizing:border-box;margin-top:6px;font:13px system-ui;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:4px}}
.act{{display:flex;gap:6px;margin-bottom:6px}}.act button{{font-size:12px;cursor:pointer}}.saved{{font-size:11px;color:var(--ok)}}
.grp{{font-size:12px;color:var(--soft)}}.pick{{margin-right:auto}}.bin{{color:var(--warn)}}figure.chosen{{outline:3px solid #2a6fd6}}
figure.binned{{opacity:.35}}#selbar{{position:fixed;bottom:0;left:0;right:0;background:var(--card);border-top:1px solid var(--line);padding:10px 16px;display:none;gap:8px;align-items:center;z-index:2}}
#selbar button{{font-size:13px;cursor:pointer}}body{{padding-bottom:60px}}
.maybe{{color:var(--soft);font-size:12px}}.maybe span{{white-space:nowrap;margin-right:6px}}.maybe button{{cursor:pointer;font-size:11px}}
body.readonly .maybe button,body.readonly .act,body.readonly textarea:placeholder-shown,body.readonly .people:placeholder-shown,body.readonly #selbar{{display:none!important}}</style></head><body>
<div class="bar"><select data-f="source"><option value="">Drive and Chat</option><option value="drive">Drive</option><option value="chat">Chat</option></select>{select("pillars", _keys("pillars"))}{select("stories", _keys("stories"))}{select("audiences", _keys("audiences"))}{select("surfaces", _keys("surfaces"))}{select("category", list(CATEGORIES))}<select id="person"><option value="">all people</option></select>
{num("fit", "fit", 1)}{num("world", "world", 1)}
<label><input type="checkbox" id="usable"> usable only</label>
<label><input type="checkbox" id="nocall"> skip {esc(CALL_LABEL)}</label>
<select id="show"><option value="active">not rejected</option><option value="keep">kept</option><option value="reject">rejected</option><option value="note">with a note</option><option value="all">all</option></select>
<input id="q" placeholder="search" size="18"><span id="n"></span><a class="act" href="/cleanup">Cleanup: copies and near-identical shots →</a>{'<a class="act" href="/faces">Faces: name people →</a>' if face_matching else ''}</div>
<div class="grid">{''.join(cards)}</div>
<div id="selbar"><b id="seln"></b>
<button id="same" title="Group them; the one marked Keep, or else the best, is kept">Same picture</button>
{'<button id="samebin" title="Group them, keep one, bin the rest of the selection">Same picture: keep one, bin the rest</button>' if allow_trash else ''}
<span class="tags">★ Keep the one you want first, or the best is kept.</span><button id="clearsel">Clear</button></div>
<p style="text-align:center"><button id="more" style="font-size:14px;padding:8px 16px;cursor:pointer"></button></p>
<script>
const live=location.protocol.startsWith('http'); if(!live) document.body.classList.add('readonly');
const sel=[...document.querySelectorAll('select[data-f]')];
const ctl=[...sel,person,fit,world,usable,nocall,show,q];
const namesOf=e=>(e.dataset.people+', '+e.dataset.maybe).split(', ').filter(Boolean);
const people=()=>{{const was=person.value,m=new Map();
 document.querySelectorAll('figure').forEach(e=>namesOf(e).forEach(x=>m.has(x.toLowerCase())||m.set(x.toLowerCase(),x)));
 if(was&&!m.has(was))m.set(was,person.selectedOptions[0].textContent);
 person.replaceChildren(new Option('all people',''),...[...m].sort((a,b)=>a[1].localeCompare(b[1])).map(([k,x])=>new Option(x,k)));person.value=was}};
people();
const ask=new URLSearchParams(location.search).get('person');
if(ask){{person.value=ask.toLowerCase();if(!person.value)person.value='';history.replaceState(null,'',location.pathname)}}
const keyOf=c=>c.id||c.dataset.f;
const saved=JSON.parse(sessionStorage.libState||'null');delete sessionStorage.libState;
if(saved)ctl.forEach(c=>{{const v=saved.v[keyOf(c)];if(v!==undefined)c.type=='checkbox'?c.checked=v:c.value=v}});
const reload=()=>{{const v={{}};ctl.forEach(c=>v[keyOf(c)]=c.type=='checkbox'?c.checked:c.value);
 sessionStorage.libState=JSON.stringify({{v,limit,y:scrollY}});location.reload()}};
const PAGE=60;let limit=saved?saved.limit:PAGE;
const f=()=>{{let t=q.value.toLowerCase(),n=0;
document.querySelectorAll('figure').forEach(e=>{{const d=e.dataset;
let s=sel.every(x=>!x.value||(d[x.dataset.f]||'').split(', ').includes(x.value))
&&(+d.fit>=+fit.value||(d.pending=='1'&&fit.value=='1'))&&(+d.global>=+world.value||(d.pending=='1'&&world.value=='1'))&&(!usable.checked||d.usable=='1')&&(!nocall.checked||d.call=='0')
&&(show.value=='all'||(show.value=='active'&&d.decision!='reject')||(show.value=='note'&&d.hasnote=='1')||d.decision==show.value)
&&(!person.value||namesOf(e).some(x=>x.toLowerCase()==person.value))
&&(!t||d.text.includes(t)||(d.people+', '+d.maybe).toLowerCase().includes(t));e.style.display=(s&&n<limit)?'':'none';n+=s}});
document.getElementById('n').textContent=Math.min(n,limit)+' of '+n+' photos';
more.style.display=n>limit?'':'none';more.textContent='Show '+Math.min(PAGE,n-limit)+' more'}};
ctl.forEach(e=>e.oninput=()=>{{limit=PAGE;f()}});
more.onclick=()=>{{limit+=PAGE;f()}};f();if(saved)scrollTo(0,saved.y);
const post=(path,body)=>fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}}).then(r=>{{if(!r.ok)throw r;return r}});
document.querySelectorAll('figure').forEach(e=>{{
 e.querySelectorAll('.act button').forEach(b=>b.onclick=()=>post('/api/decide',{{id:e.id,decision:b.dataset.d}}).then(()=>{{e.dataset.decision=b.dataset.d;f()}}).catch(()=>alert('Not saved: is the app running?')));
 const pk=e.querySelector('.pick input');pk.onchange=()=>{{e.classList.toggle('chosen',pk.checked);bar()}};
 const bn=e.querySelector('.bin');if(bn)bn.onclick=()=>{{
  if(e.dataset.spare!='1'&&!confirm('No better copy of this photo is kept in the library. Move it to Drive’s bin anyway? (You can restore it from the bin for 30 days.)'))return;
  bn.disabled=true;bn.textContent='Binning… (first time: approve on the Google page)';
  post('/api/trash',{{id:e.id,any:true}}).then(()=>{{e.classList.add('binned');bn.textContent='Undo';bn.disabled=false;
   bn.onclick=()=>post('/api/trash',{{id:e.id,undo:true}}).then(reload).catch(x=>x.text().then(alert))}})
  .catch(x=>{{(x.text?x.text():Promise.resolve(String(x))).then(alert);bn.disabled=false;bn.textContent='Bin'}})}};
 const ta=e.querySelector('textarea'),ok=e.querySelector('.saved');
 ta.onchange=()=>post('/api/note',{{id:e.id,note:ta.value}}).then(()=>{{e.dataset.hasnote=ta.value.trim()?'1':'0';ok.textContent='saved';setTimeout(()=>ok.textContent='',1500)}}).catch(()=>ok.textContent='not saved');
 e.querySelectorAll('.maybe button').forEach(b=>b.onclick=()=>{{const s=b.closest('span');
  post('/api/people/'+b.dataset.r,{{id:e.id,name:s.dataset.n}}).then(r=>r.json()).then(o=>{{
   pp.value=e.dataset.people=o.people;e.dataset.maybe=o.maybe;s.remove();if(!o.maybe)e.querySelector('.maybe').remove();people()}}).catch(()=>ok.textContent='not saved')}});
 const pp=e.querySelector('.people');
 pp.onchange=()=>post('/api/people',{{id:e.id,people:pp.value}}).then(r=>r.json()).then(o=>{{pp.value=e.dataset.people=o.people;people();ok.textContent='saved';setTimeout(()=>ok.textContent='',1500)}}).catch(()=>ok.textContent='not saved');
}});
const chosen=()=>[...document.querySelectorAll('figure.chosen')].map(e=>e.id);
const bar=()=>{{const n=chosen().length;selbar.style.display=n?'flex':'none';seln.textContent=n+' selected'}};
clearsel.onclick=()=>{{document.querySelectorAll('figure.chosen').forEach(e=>{{e.classList.remove('chosen');e.querySelector('.pick input').checked=false}});bar()}};
const group=binIt=>{{const ids=chosen();if(ids.length<2)return alert('Select at least two photos.');
 if(binIt&&!confirm('Keep one of these '+ids.length+' photos and move the other selected ones you own to Drive’s bin?'))return;
 seln.textContent=binIt?'Binning… (first time: approve on the Google page)':'Saving…';
 post('/api/group',{{ids,bin_spares:binIt}}).then(r=>r.json()).then(o=>{{
  if(o.not_binned&&o.not_binned.length)alert(o.binned.length+' binned. Not binned: '+o.not_binned.map(x=>x.why).join('; '));
  reload()}}).catch(x=>{{(x.text?x.text():Promise.resolve(String(x))).then(alert);bar()}})}};
same.onclick=()=>group(false);
if(window.samebin)samebin.onclick=()=>group(true);
</script></body></html>"""


def cmd_gallery(cfg, args):
    db = open_db(cfg)
    out = cfg["library_dir"] / "gallery.html"
    out.write_text(render_page(db, cfg["library_dir"]))
    n = db.execute("SELECT COUNT(*) FROM photos WHERE status='tagged'").fetchone()[0]
    print(f"gallery: {n} photos -> {out} (read-only copy; the app is `serve`)")


def cmd_serve(cfg, args):
    """The library as a local app: browse, keep, reject, note and name. Listens on this Mac only."""
    import http.server
    import threading
    FACES_LOCK = threading.Lock()  # one answer at a time: each one re-matches the whole library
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
                return self._send(200, render_page(open_db(cfg), lib, bool(cfg.get("allow_drive_trash")), bool(cfg.get("face_matching"))))
            if path == "/cleanup":
                return self._send(200, render_cleanup(open_db(cfg), lib, bool(cfg.get("allow_drive_trash"))))
            if cfg.get("face_matching") and path == "/faces":
                import faces
                return self._send(200, faces.render(open_db(cfg)))
            if cfg.get("face_matching") and path.startswith("/face/") and path[6:-4].isdigit():
                import faces
                jpeg = faces.thumb(open_db(cfg), int(path[6:-4]))
                return self._send(200, jpeg, "image/jpeg") if jpeg else self._send(404, "not found", "text/plain")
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
                if self.path == "/api/group":
                    try:
                        try:
                            out = group_photos(cfg, db, body.get("ids") or [], bool(body.get("bin_spares")))
                        except NeedsSignIn:
                            credentials(cfg, DRIVE_TRASH_SCOPES)
                            out = group_photos(cfg, db, body.get("ids") or [], bool(body.get("bin_spares")))
                    except PermissionError as e:
                        return self._send(409, str(e), "text/plain")
                    return self._send(200, json.dumps(out), "application/json")
                if self.path.startswith(("/api/faces/", "/api/people/")) and cfg.get("face_matching"):
                    import faces
                    with FACES_LOCK:
                        if not faces.answer(db, self.path, body):
                            return self._send(400, "bad request", "text/plain")
                        db.commit()
                    r = db.execute("SELECT people, people_auto FROM photos WHERE id=?", (body.get("id"),)).fetchone()
                    return self._send(200, json.dumps({"ok": True, "people": (r and r["people"]) or "",
                                                       "maybe": (r and r["people_auto"]) or ""}), "application/json")
                if not db.execute("SELECT 1 FROM photos WHERE id=?", (body.get("id"),)).fetchone():
                    return self._send(404, "no such photo", "text/plain")
                now = dt.datetime.now().isoformat(timespec="seconds")
                if self.path == "/api/decide" and body.get("decision") in ("keep", "reject", ""):
                    db.execute("UPDATE photos SET decision=? WHERE id=?", (body["decision"] or None, body["id"]))
                elif self.path == "/api/trash":
                    try:
                        try:
                            trash_photo(cfg, db, body["id"], undo=bool(body.get("undo")), any_photo=bool(body.get("any")))
                        except NeedsSignIn:
                            # first bin: open Google's approval page in the browser, wait for it, then bin
                            credentials(cfg, DRIVE_TRASH_SCOPES)
                            trash_photo(cfg, db, body["id"], undo=bool(body.get("undo")), any_photo=bool(body.get("any")))
                    except (PermissionError, NeedsSignIn) as e:
                        return self._send(409, str(e), "text/plain")
                elif self.path == "/api/note":
                    note = (body.get("note") or "").strip()[:4000]
                    db.execute("UPDATE photos SET note=?, note_at=? WHERE id=?", (note or None, now if note else None, body["id"]))
                elif self.path == "/api/people":
                    people = clean_people((body.get("people") or "")[:1000])
                    db.execute("UPDATE photos SET people=? WHERE id=?", (people or None, body["id"]))
                    if cfg.get("face_matching"):
                        import faces
                        faces.setup(db)
                        faces.learn(db, body["id"])
                        faces.write_names(db)
                    db.commit()
                    return self._send(200, json.dumps({"ok": True, "people": people}), "application/json")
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
    """Every photo with a note, a decision or names, for reading a note beside its image."""
    db = open_db(cfg)
    for r in db.execute("SELECT * FROM photos WHERE note IS NOT NULL OR decision IS NOT NULL "
                        "OR people IS NOT NULL OR people_auto IS NOT NULL ORDER BY note_at DESC"):
        print(f"--- {r['id']}  [{r['decision'] or 'no decision'}]")
        print(f"image: {r['local_path']}\nfrom: {r['folder'] or r['place']}  ({(r['created'] or '')[:10]})")
        if r["people"]:
            print(f"people (left to right): {r['people']}")
        if r["people_auto"]:
            print(f"suggested by face matching, not confirmed: {r['people_auto']}")
        print(f"gemini: {r['description']}\nhook: {r['story_hook']}\nnote ({r['note_at']}): {r['note']}\n")


def cmd_export(cfg, args):
    db = open_db(cfg)
    cols = ["id", "category", "usable", "brand_fit", "pillars", "stories", "audiences", "surfaces",
            "flags", "faces", "quality", "authenticity", "global_read", "global_issues", "reshoot",
            "setting_fixes", "crop_rescue", "decision", "note", "people", "people_auto", "story_hook", "created", "folder", "place",
            "account", "description", "alt_text", "tags", "link", "local_path", "status"]
    out = cfg["library_dir"] / "catalog.csv"
    with out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in db.execute(f"SELECT {', '.join(cols)} FROM photos ORDER BY created DESC"):
            w.writerow(list(r))
    counts = db.execute("SELECT status, COUNT(*) FROM photos GROUP BY status").fetchall()
    print(f"export: {out}  ({', '.join(f'{s} {n}' for s, n in counts)})")


# ---------------------------------------------------------------- cleanup: copies and near-identical shots

def cmd_similar(cfg, args):
    """Group the library's near-identical shots (same moment, a pose apart) by their 256-bit
    difference hash, and fetch owner, size and bin rights for every Drive copy that could go."""
    db = open_db(cfg)
    # binned photos stay in their group (never as its keeper), so the Cleanup page can still undo them
    rows = db.execute("SELECT id, ahash, manual_group FROM photos WHERE status='tagged' "
                      "AND (ahash IS NOT NULL OR manual_group IS NOT NULL)").fetchall()
    hashes = [int(r["ahash"], 2) if r["ahash"] else None for r in rows]
    ones = [bin(h).count("1") if h is not None else -999 for h in hashes]
    limit = int(cfg["similar_max_distance"])
    parent = list(range(len(rows)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted((i for i in range(len(rows)) if hashes[i] is not None), key=lambda i: ones[i])
    # (two hashes differ by at least their bit-count gap)
    for a, i in enumerate(order):
        for j in order[a + 1:]:
            if ones[j] - ones[i] > limit:
                break
            if bin(hashes[i] ^ hashes[j]).count("1") <= limit:
                parent[root(i)] = root(j)
    marked = {}  # photos you marked as the same picture stay together whatever the hash says
    for i, r in enumerate(rows):
        if r["manual_group"]:
            if r["manual_group"] in marked:
                parent[root(i)] = root(marked[r["manual_group"]])
            else:
                marked[r["manual_group"]] = i
    groups = {}
    for i in range(len(rows)):
        groups.setdefault(root(i), []).append(rows[i]["id"])
    db.execute("UPDATE photos SET similar_group=NULL")
    for members in groups.values():
        if len(members) > 1:
            gid = min(members)
            db.executemany("UPDATE photos SET similar_group=? WHERE id=?", [(gid, m) for m in members])
    db.commit()
    n_groups = sum(len(m) > 1 for m in groups.values())

    # owner, size and bin rights, for Drive copies not yet looked up
    need = db.execute("SELECT * FROM photos WHERE source='drive' AND trashed_at IS NULL "
                      "AND size_bytes IS NULL AND (status='duplicate' OR similar_group IS NOT NULL)").fetchall()
    drive_meta(cfg, db, need)
    plan = cleanup_plan(db)
    spare = [s for g in plan for s in g["spares"] if s["source"] == "drive"]
    print(f"similar: {n_groups} groups of near-identical shots, {sum(g['kind'] == 'copies' for g in plan)} "
          f"photos with exact copies; {len(spare)} spare Drive copies, "
          f"{sum(s['size_bytes'] or 0 for s in spare) / 1e6:.0f} MB")


def drive_meta(cfg, db, rows):
    """Look up owner, size and bin rights for these Drive photos and store them."""
    cache = {}
    for r in rows:
        user = acting_user(cfg, r["account"])
        cache.setdefault(user, service(cfg, "drive", "v3", DRIVE_SCOPES, user))
        try:
            f = run(cache[user].files().get(
                fileId=r["file_id"], supportsAllDrives=True,
                fields="size, quotaBytesUsed, trashed, owners(emailAddress), driveId, capabilities(canTrash)"))
        except Exception as e:
            if "404" in str(e) or "notFound" in str(e):
                db.execute("UPDATE photos SET trashed_at=? WHERE id=?", ("gone", r["id"]))
            continue
        owner = "shared drive" if f.get("driveId") else ((f.get("owners") or [{}])[0].get("emailAddress") or "")
        db.execute("UPDATE photos SET owner=?, can_trash=?, size_bytes=?, trashed_at=? WHERE id=?",
                   (owner, int(bool(f.get("capabilities", {}).get("canTrash"))),
                    int(f.get("quotaBytesUsed") or f.get("size") or 0),
                    "outside the app" if f.get("trashed") else None, r["id"]))
    db.commit()


def group_photos(cfg, db, ids, bin_spares=False):
    """Mark these photos as the same picture: one group with their existing groups, remembered
    through every later `similar` run. With bin_spares, bin every spare you can bin straight away.
    Returns which photo is kept, which were binned, and why any were not."""
    ids = [i for i in dict.fromkeys(ids) if db.execute(
        "SELECT 1 FROM photos WHERE id=? AND status='tagged' AND trashed_at IS NULL", (i,)).fetchone()]
    if len(ids) < 2:
        raise PermissionError("Select at least two photos in the library.")
    marks = ", ".join("?" for _ in ids)
    old_groups = [r[0] for r in db.execute(f"SELECT DISTINCT similar_group FROM photos WHERE id IN ({marks}) "
                                           "AND similar_group IS NOT NULL", ids)]
    old_marks = [r[0] for r in db.execute(f"SELECT DISTINCT manual_group FROM photos WHERE id IN ({marks}) "
                                          "AND manual_group IS NOT NULL", ids)]
    members = set(ids)
    for g in old_groups:
        members |= {r[0] for r in db.execute("SELECT id FROM photos WHERE similar_group=?", (g,))}
    for g in old_marks:
        members |= {r[0] for r in db.execute("SELECT id FROM photos WHERE manual_group=?", (g,))}
    gid = min(members)
    db.executemany("UPDATE photos SET similar_group=? WHERE id=?", [(gid, m) for m in members])
    db.executemany("UPDATE photos SET manual_group=? WHERE id=?",
                   [(gid, m) for m in set(ids) | {r[0] for g in old_marks for r in db.execute(
                       "SELECT id FROM photos WHERE manual_group=?", (g,))}])
    db.commit()
    drive_meta(cfg, db, db.execute(f"SELECT * FROM photos WHERE source='drive' AND size_bytes IS NULL "
                                   f"AND id IN ({', '.join('?' for _ in members)})", list(members)).fetchall())
    group = next(g for g in cleanup_plan(db) if g["id"] == gid)
    out = {"kept": [k["id"] for k in group["keep"]], "binned": [], "not_binned": []}
    if bin_spares:
        for sp in group["spares"]:
            if sp["trashed_at"] or sp["id"] not in ids:  # only the photos you selected, never others in the group
                continue
            if sp["why_not"]:
                out["not_binned"].append({"id": sp["id"], "why": sp["why_not"]})
                continue
            trash_photo(cfg, db, sp["id"])
            out["binned"].append(sp["id"])
    return out


def rank(r):
    """The copy to keep: one you marked Keep, then the best read, then Drive over Chat, then pixels."""
    return ((r["decision"] == "keep"), r["global_read"] or 0, r["brand_fit"] or 0, r["quality"] or 0,
            r["source"] == "drive", (r["width"] or 0) * (r["height"] or 0))


def cleanup_plan(db):
    """Groups to clean up. A group's keepers are every photo you marked Keep, or else its best one.
    Exact copies (status 'duplicate') follow their original: they are spares whatever happens.
    Each spare carries why it can or cannot go to the bin from here."""
    rows = {r["id"]: dict(r) for r in db.execute(
        "SELECT * FROM photos WHERE trashed_at IS NULL AND (similar_group IS NOT NULL OR status='duplicate' "
        "OR id IN (SELECT duplicate_of FROM photos WHERE status='duplicate'))")}
    trashed = {r["id"]: dict(r) for r in db.execute(
        "SELECT * FROM photos WHERE trashed_at IS NOT NULL AND trashed_at NOT IN ('gone', 'outside the app')")}
    copies = {}
    for r in list(rows.values()) + list(trashed.values()):
        if r["status"] == "duplicate" and r["duplicate_of"]:
            copies.setdefault(r["duplicate_of"], []).append(r)
    plan, seen = [], set()
    by_group = {}
    for r in rows.values():
        if r["similar_group"] and r["status"] == "tagged":
            by_group.setdefault(r["similar_group"], []).append(r)
    for r in trashed.values():  # still shown in their group, with Undo
        if r["similar_group"] and r["status"] == "tagged" and r["similar_group"] in by_group:
            by_group[r["similar_group"]].append(r)
    for gid, members in by_group.items():
        live = [m for m in members if not m["trashed_at"]]
        if not live:
            continue
        keep = [m for m in live if m["decision"] == "keep"] or [max(live, key=rank)]
        keep_ids = {m["id"] for m in keep}
        spares = [m for m in members if m["id"] not in keep_ids]
        for m in members:
            spares += copies.get(m["id"], [])
            seen.add(m["id"])
        plan.append({"kind": "similar", "id": gid, "keep": keep, "spares": spares})
    for oid, cs in copies.items():
        if oid in seen or oid not in rows:
            continue
        plan.append({"kind": "copies", "id": oid, "keep": [rows[oid]], "spares": cs})
    me = None
    for g in plan:
        g["keeper_in_drive"] = any(k["source"] == "drive" for k in g["keep"])
        for s in g["spares"]:
            s["why_not"] = ("in Chat: only its sender can remove it" if s["source"] != "drive"
                            else "" if s["can_trash"] else
                            ("not looked up yet: run `similar`" if s["can_trash"] is None else
                             f"owned by {(s['owner'] or 'someone else').split('@')[0]}: only they can bin it"))
        g["bytes"] = sum((s["size_bytes"] or 0) for s in g["spares"] if not s["why_not"] and not s["trashed_at"])
    # order by everything the group could free, binned or not, so binning one never moves its group
    plan.sort(key=lambda g: (-sum((s["size_bytes"] or 0) for s in g["spares"] if not s["why_not"]), g["id"]))
    return plan


def spare_status(db, photo_id):
    """Why this photo may (or may not) go to the bin, decided afresh from the catalog."""
    for g in cleanup_plan(db):
        for s in g["spares"]:
            if s["id"] == photo_id:
                return s["why_not"] or None
    return "not a spare copy: it is the one kept in its group"


def render_cleanup(db, lib, allow_trash):
    plan = cleanup_plan(db)
    esc = lambda x: html.escape(str(x) if x is not None else "")
    mb = lambda b: f"{(b or 0) / 1e6:.1f} MB"
    rel = lambda r: os.path.relpath(r["local_path"], lib) if r.get("local_path") else ""
    binnable = [s for g in plan for s in g["spares"] if not s["why_not"] and not s["trashed_at"]]
    others = [s for g in plan for s in g["spares"] if s["source"] == "drive" and s["why_not"] and not s["trashed_at"]]
    binned = db.execute("SELECT COUNT(*), SUM(size_bytes) FROM photos WHERE trashed_at IS NOT NULL "
                        "AND trashed_at NOT IN ('gone', 'outside the app')").fetchone()
    by_owner = {}
    for s in others:
        by_owner[s["why_not"]] = by_owner.get(s["why_not"], 0) + 1

    def card(r, keeper, img_from=None):
        src = rel(img_from or r)
        where = ("Drive · " if r["source"] == "drive" else "Chat · ") + (r["folder"] or r["place"] or "")
        link = r["link"] if r["source"] == "drive" else ""
        if keeper:
            act = '<p class="keep">Kept</p>'
        elif r["trashed_at"]:
            act = (f'<p class="gone">In Drive’s bin · <button data-a="undo">Undo</button></p>')
        elif r["why_not"]:
            act = f'<p class="why">{esc(r["why_not"])}</p>'
        elif allow_trash:
            act = f'<p><button data-a="trash">Move to Drive bin</button> <span class="sz">{mb(r["size_bytes"])}</span></p>'
        else:
            act = f'<p class="why">Binning is off: set "allow_drive_trash": true · {mb(r["size_bytes"])}</p>'
        alsokeep = ('' if keeper or r["status"] != "tagged" or r["trashed_at"]
                    else '<button data-a="keep" class="alt">Keep this too</button>')
        unkeep = ('<button data-a="unkeep" class="alt">Not this one</button>'
                  if keeper and r["decision"] == "keep" else '')
        return (f'<figure id="{esc(r["id"])}" class="{"k" if keeper else "s"}{" t" if r["trashed_at"] else ""}">'
                + (f'<img loading="lazy" src="{esc(src)}">' if src else '<div class="noimg">same picture as the kept one</div>')
                + f'<figcaption>{act}<small>{esc(where)}<br>{esc(r["name"])} · {(r["created"] or "")[:10]}'
                + (f' · world {r["global_read"]} fit {r["brand_fit"]}' if r["global_read"] else '')
                + (f'<br><a href="{esc(link)}" target="_blank">Open in Drive</a>' if link else '')
                + f'</small>{alsokeep}{unkeep}</figcaption></figure>')

    sections = []
    for g in plan:
        head = ("Exact copies" if g["kind"] == "copies" else "Near-identical shots")
        warn = "" if g["keeper_in_drive"] else '<p class="why">The kept photo is in Chat: binning the Drive copies leaves it only there.</p>'
        cards = [card(k, True) for k in g["keep"]]
        for s in g["spares"]:
            img = None
            if s["status"] == "duplicate":
                img = next((k for k in g["keep"] if k["id"] == s["duplicate_of"]), None) or g["keep"][0]
            cards.append(card(s, False, img))
        can = sum(1 for s in g["spares"] if not s["why_not"] and not s["trashed_at"])
        allbtn = (f' <button data-all="{esc(g["id"])}">Move all {can} to the bin</button>'
                  if allow_trash and can > 1 else "")
        binned_here = any(s["trashed_at"] for s in g["spares"])
        sections.append(f'<section data-can="{int(can > 0 or binned_here)}"><h3>{head} · {len(g["spares"])} spare · '
                        f'{mb(g["bytes"])} you can free{allbtn}</h3>{warn}<div class="row">{"".join(cards)}</div></section>')

    owners = "".join(f"<li>{esc(k)}: {v}</li>" for k, v in sorted(by_owner.items(), key=lambda x: -x[1]))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Photo Library · Cleanup</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>:root{{--bg:#fafafa;--card:#fff;--line:#ddd;--ink:#222;--soft:#555;--warn:#a33;--ok:#1d6b3a}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161616;--card:#222;--line:#333;--ink:#ddd;--soft:#aaa;--warn:#e88;--ok:#7c7}}}}
body{{font:14px system-ui;margin:16px;background:var(--bg);color:var(--ink)}}a{{color:inherit}}
section{{border-top:1px solid var(--line);padding:8px 0 16px}}h3{{font-size:14px;margin:4px 0 8px}}
.row{{display:flex;gap:10px;overflow-x:auto}}figure{{margin:0;flex:0 0 220px;background:var(--card);border:1px solid var(--line);border-radius:6px;overflow:hidden}}
figure.k{{outline:2px solid var(--ok)}}figure.t{{opacity:.45}}img,.noimg{{width:100%;aspect-ratio:4/3;object-fit:cover;display:block}}
.noimg{{display:flex;align-items:center;justify-content:center;color:var(--soft);font-size:12px}}
figcaption{{padding:6px 8px;line-height:1.4}}figcaption p{{margin:2px 0 4px}}small{{color:var(--soft);font-size:12px;word-break:break-word}}
.keep{{color:var(--ok);font-weight:600}}.why{{color:var(--warn);font-size:12px}}.gone{{font-size:12px}}.sz{{color:var(--soft);font-size:12px}}
button{{cursor:pointer;font-size:12px}}button.alt{{margin-top:4px;margin-right:4px}}.bar{{position:sticky;top:0;background:var(--bg);padding:8px 0;z-index:1}}</style></head><body>
<p><a href="/">← Library</a></p>
<h2>Cleanup</h2>
<p>{len(binnable)} spare Drive copies you can move to the bin ({mb(sum(s["size_bytes"] or 0 for s in binnable))}).
Binned so far: {binned[0]} ({mb(binned[1])}). Drive keeps binned files for 30 days; Undo here, or restore them in Drive.</p>
<p>The green photo in each group is kept: the one you marked Keep, otherwise the best read. Use <b>Keep this too</b> when a spare is a different picture.
Nothing goes to the bin until you click.</p>
{f"<details><summary>{len(others)} spare Drive copies belong to others</summary><ul>{owners}</ul></details>" if others else ""}
<div class="bar"><label><input type="checkbox" id="mine" checked> only groups with something I can bin</label> <span id="n"></span></div>
{"".join(sections)}
<script>
const reload=()=>{{sessionStorage.cleanupY=scrollY;location.reload()}};
if(sessionStorage.cleanupY){{scrollTo(0,+sessionStorage.cleanupY);delete sessionStorage.cleanupY}}
const f=()=>{{let n=0;document.querySelectorAll('section').forEach(s=>{{const on=!mine.checked||s.dataset.can=='1';s.style.display=on?'':'none';n+=on}});
document.getElementById('n').textContent=n+' groups'}};mine.oninput=f;f();
const post=(path,body)=>fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}})
 .then(async r=>{{if(!r.ok)throw new Error(await r.text());return r}});
const act=(id,a)=>a=='keep'||a=='unkeep'?post('/api/decide',{{id,decision:a=='keep'?'keep':''}}):post('/api/trash',{{id,undo:a=='undo'}});
document.querySelectorAll('figure button').forEach(b=>b.onclick=()=>{{b.disabled=true;
 if(b.dataset.a=='trash')b.textContent='Binning… (first time: approve on the Google page that opens)';
 act(b.closest('figure').id,b.dataset.a).then(reload).catch(e=>{{alert(e.message);b.disabled=false}})}});
document.querySelectorAll('button[data-all]').forEach(b=>b.onclick=async()=>{{b.disabled=true;
 for(const x of b.closest('section').querySelectorAll('button[data-a=trash]')){{
  try{{await act(x.closest('figure').id,'trash')}}catch(e){{alert(e.message);break}}}}
 reload()}});
</script></body></html>"""


def trash_photo(cfg, db, photo_id, undo=False, any_photo=False):
    """Move one Drive photo to Drive's bin, or take it back out. From the Cleanup page
    (any_photo False) it refuses anything that is not a spare by the catalog's own reckoning at
    this moment; from the library, where you see the photo itself, any photo you can bin goes."""
    if not cfg.get("allow_drive_trash"):
        raise PermissionError('Binning is off. Set "allow_drive_trash": true in the config.')
    r = db.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
    if not r or r["source"] != "drive":
        raise PermissionError("Only Drive photos can be binned from here.")
    if not undo:
        if r["trashed_at"]:
            raise PermissionError("Already in the bin.")
        if r["can_trash"] is None:
            drive_meta(cfg, db, [r])
            r = db.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        if any_photo:
            if not r["can_trash"]:
                raise PermissionError(f"Not binned: owned by {(r['owner'] or 'someone else').split('@')[0]}: "
                                      "only they can bin it.")
        else:
            why = spare_status(db, photo_id)
            if why:
                raise PermissionError(f"Not binned: {why}.")
    elif r["trashed_at"] in (None, "gone", "outside the app"):
        raise PermissionError("This one was not binned from here.")
    drive = service(cfg, "drive", "v3", DRIVE_TRASH_SCOPES, acting_user(cfg, r["account"]), interactive=False)
    run(drive.files().update(fileId=r["file_id"], body={"trashed": not undo}, supportsAllDrives=True, fields="id, trashed"))
    db.execute("UPDATE photos SET trashed_at=? WHERE id=?",
               (None if undo else dt.datetime.now().isoformat(timespec="seconds"), photo_id))
    db.commit()


def cmd_faces(cfg, args):
    """Find and match faces on this computer (opt-in; see faces.py), or erase all face data."""
    import faces
    db = open_db(cfg)
    faces.erase(db) if args.erase else faces.cmd_faces(cfg, db, args.limit)


def cmd_signin(cfg, args):
    """Sign in once more, in a browser, to add write access to Drive for the bin button."""
    if cfg.get("auth", {}).get("mode") == "service_account":
        sys.exit("Service-account mode: add the scope https://www.googleapis.com/auth/drive to the delegation instead.")
    scopes = DRIVE_TRASH_SCOPES if cfg.get("allow_drive_trash") else []
    credentials(cfg, scopes)
    print("signin: done" + (", with write access to Drive for the bin button" if scopes else ""))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["scan", "tag", "gallery", "export", "run", "serve", "notes", "similar", "signin", "faces"])
    p.add_argument("--config", default=str(HERE / "config.json"))
    p.add_argument("--limit", type=int, default=0, help="stop after this many images (for a trial)")
    p.add_argument("--sample", action="store_true", help="tag a random spread instead of the usual order")
    p.add_argument("--erase", action="store_true", help="with `faces`: delete all face data and suggested names")
    args = p.parse_args()
    cfg = load_config(args.config)
    load_brand(cfg.get("brand_file", "brand.json"))
    steps = {"scan": [cmd_scan], "tag": [cmd_tag], "gallery": [cmd_gallery], "export": [cmd_export],
             "run": [cmd_scan, cmd_tag, cmd_similar, cmd_gallery, cmd_export], "serve": [cmd_serve],
             "notes": [cmd_notes], "similar": [cmd_similar], "signin": [cmd_signin], "faces": [cmd_faces]}[args.command]
    if args.command == "run" and cfg.get("face_matching"):
        steps.insert(3, cmd_faces)
    for step in steps:
        step(cfg, args)


if __name__ == "__main__":
    main()
