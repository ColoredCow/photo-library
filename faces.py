"""The Faces page: you name a face once, and the other photos of that person get the name.

Off unless the config says "face_matching": true. Everything runs on this computer with two small
open-source models from OpenCV: YuNet finds faces, SFace turns each into 128 numbers that can be
compared. No face, name or number is sent anywhere, to Gemini or anyone else.

A name the app puts on a photo is only ever a suggestion, kept apart (photos.people_auto) from the
names a person typed (photos.people), which this module never changes unless you press "Right".
"""
import hashlib
import html
import io
import json
import os
import pathlib
import sys
import urllib.request

ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
MODELS = {  # file: (address, SHA-256 as OpenCV publishes it)
    "face_detection_yunet_2023mar.onnx": (
        ZOO + "face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        ZOO + "face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
MIN_FACE = 45       # pixels: smaller faces are not compared, they match too many people
GROUP_AT = 0.52     # how alike two groups must be, on average, to become one person
SURE = 0.52         # this alike to a named person: the name is suggested on the photo
ASK = 0.46          # between the two, the page asks "Is this ...?"
CLEAR = 0.08        # and it must beat the next person by this much
ENOUGH = 5          # faces of a person needed before anything is matched to them: one face is a poor
                    # likeness and pulls in other people, so until then it is only a hint on the page
MIN_GROUP = 3       # people seen in fewer photos than this are not asked about
PER_PAGE = 20


# ---------------------------------------------------------------- storage

def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS people (
        id INTEGER PRIMARY KEY, name TEXT, hidden INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS faces (
        id INTEGER PRIMARY KEY, photo_id TEXT, x REAL, y REAL, w REAL, h REAL, px INTEGER, vec BLOB,
        grp INTEGER, person INTEGER, how TEXT, not_people TEXT, later INTEGER DEFAULT 0)""")
    # how: 'typed' (from the People box), 'yes' (you confirmed it), 'group' (you named its group),
    #      'auto' (matched), 'maybe' (the page asks)
    db.execute("CREATE INDEX IF NOT EXISTS faces_photo ON faces (photo_id)")
    db.execute("CREATE TABLE IF NOT EXISTS face_scans (photo_id TEXT PRIMARY KEY)")


def names(text):
    return [n for n in (text or "").split(", ") if n]


def person_id(db, name):
    """The person with this name, whatever the capitals; made if new, matched again if stopped."""
    for r in db.execute("SELECT id, name FROM people"):
        if r["name"].lower() == name.lower():
            db.execute("UPDATE people SET hidden=0 WHERE id=?", (r["id"],))
            return r["id"]
    return db.execute("INSERT INTO people (name) VALUES (?)", (name,)).lastrowid


# ---------------------------------------------------------------- finding faces

def fetch_models(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for name, (url, sha) in MODELS.items():
        path = folder / name
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
            continue
        print(f"faces: downloading {name} from OpenCV")
        data = urllib.request.urlopen(url, timeout=120).read()
        if hashlib.sha256(data).hexdigest() != sha:
            sys.exit(f"faces: {name} is not the file OpenCV published; nothing was saved.")
        path.write_bytes(data)


def _start(folder):
    global _find, _read
    import cv2
    cv2.setNumThreads(1)
    _find = cv2.FaceDetectorYN.create(os.path.join(folder, "face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.8)
    _read = cv2.FaceRecognizerSF.create(os.path.join(folder, "face_recognition_sface_2021dec.onnx"), "")


def _look(job):
    """Every face in one photo: where it is (as fractions of the photo), its size and its numbers."""
    import cv2
    import numpy as np
    photo_id, path = job
    img = cv2.imread(path)
    if img is None:
        return photo_id, None
    h, w = img.shape[:2]
    _find.setInputSize((w, h))
    found = _find.detect(img)[1]
    out = []
    for f in (found if found is not None else []):
        v = _read.feature(_read.alignCrop(img, f))[0].astype(np.float32)
        v /= (np.linalg.norm(v) or 1)
        out.append((float(f[0] / w), float(f[1] / h), float(f[2] / w), float(f[3] / h),
                    int(min(f[2], f[3])), v.tobytes()))
    return photo_id, out


def cmd_faces(cfg, db, limit=0):
    """Look for faces in photos not looked at yet, group the unnamed ones, and match the named."""
    setup(db)
    if not cfg.get("face_matching"):
        sys.exit('Face matching is off. Read "Faces" in the README, then set "face_matching": true in the config.')
    os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
    try:
        import cv2  # noqa: F401
    except ImportError:
        sys.exit("faces: first run  pip3 install -r requirements-faces.txt")
    import multiprocessing
    models = cfg["library_dir"] / "models"
    fetch_models(models)
    todo = db.execute("SELECT id, local_path FROM photos WHERE status='tagged' AND trashed_at IS NULL "
                      "AND local_path IS NOT NULL AND id NOT IN (SELECT photo_id FROM face_scans) "
                      "ORDER BY created DESC" + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
    found = 0
    if todo:
        jobs = [(r["id"], r["local_path"]) for r in todo]
        workers = max(1, min(6, (os.cpu_count() or 2) - 2, len(jobs)))
        with multiprocessing.get_context("spawn").Pool(workers, _start, (str(models),)) as pool:
            for n, (photo_id, faces) in enumerate(pool.imap_unordered(_look, jobs, chunksize=8), 1):
                if faces is None:
                    continue  # unreadable now; tried again next time
                db.executemany("INSERT INTO faces (photo_id, x, y, w, h, px, vec) VALUES (?,?,?,?,?,?,?)",
                               [(photo_id, *f) for f in faces])
                db.execute("INSERT OR REPLACE INTO face_scans VALUES (?)", (photo_id,))
                found += len(faces)
                if n % 100 == 0:
                    db.commit()  # an interrupted run keeps what it has
                if n % 1000 == 0:
                    print(f"  {n} of {len(jobs)} photos looked at")
        db.commit()
    for r in db.execute("SELECT id FROM photos WHERE people IS NOT NULL").fetchall():
        learn(db, r["id"])
    match(db)
    group(db)
    db.commit()
    c = lambda q: db.execute(q).fetchone()[0]
    print(f"faces: {len(todo)} photos looked at, {found} faces found; "
          f"{c('SELECT COUNT(DISTINCT grp) FROM faces WHERE grp IS NOT NULL AND person IS NULL')} groups to name, "
          f"{c('SELECT COUNT(*) FROM photos WHERE people_auto IS NOT NULL')} photos with suggested names")


# ---------------------------------------------------------------- who is who

def learn(db, photo_id):
    """Use the names typed on a photo. Only when there is one name for each face, because then
    left to right says which is which; otherwise nothing is assumed."""
    db.execute("UPDATE faces SET person=NULL, how=NULL WHERE photo_id=? AND how='typed'", (photo_id,))
    typed = names(db.execute("SELECT people FROM photos WHERE id=?", (photo_id,)).fetchone()[0])
    faces = db.execute("SELECT id FROM faces WHERE photo_id=? ORDER BY x + w / 2", (photo_id,)).fetchall()
    stopped = {r["name"].lower() for r in db.execute("SELECT name FROM people WHERE hidden=1")}
    if typed and len(typed) == len(faces):
        for name, f in zip(typed, faces):
            if name.lower() in stopped:
                continue
            db.execute("UPDATE faces SET person=?, how='typed', not_people=NULL WHERE id=?", (person_id(db, name), f["id"]))


def _vectors(rows):
    import numpy as np
    return np.frombuffer(b"".join(r["vec"] for r in rows), dtype=np.float32).reshape(-1, 128)


def _unit(v):
    import numpy as np
    return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)


def match(db):
    """Compare every face nobody has answered for with the people named so far, afresh each time,
    and write the clear matches to photos.people_auto."""
    import numpy as np
    db.execute("UPDATE faces SET person=NULL, how=NULL WHERE how IN ('auto', 'maybe')")
    known = db.execute("SELECT id, grp, person, how, vec FROM faces WHERE person IS NOT NULL AND px >= ?", (MIN_FACE,)).fetchall()
    rest = db.execute("SELECT f.id, f.photo_id, f.not_people, f.vec FROM faces f JOIN photos p ON p.id=f.photo_id "
                      "WHERE f.person IS NULL AND f.px >= ? AND p.trashed_at IS NULL", (MIN_FACE,)).fetchall()
    if known and rest:
        V = _vectors(known)
        looks = {}  # one person can have several looks: all their faces together, and each group you named
        for i, r in enumerate(known):
            looks.setdefault((r["person"], None), []).append(i)
            if r["how"] == "group":
                looks.setdefault((r["person"], r["grp"]), []).append(i)
        looks = {k: v for k, v in looks.items() if len(v) >= ENOUGH}
        keys = list(looks)
    if known and rest and looks:
        S = _vectors(rest) @ _unit(np.stack([V[i].mean(axis=0) for i in looks.values()])).T
        ids = sorted({p for p, _ in keys})
        best = np.stack([S[:, [i for i, k in enumerate(keys) if k[0] == p]].max(axis=1) for p in ids], axis=1)
        taken = {(r["photo_id"], r["person"]) for r in db.execute(
            "SELECT photo_id, person FROM faces WHERE person IS NOT NULL")}
        hidden = {r["id"] for r in db.execute("SELECT id FROM people WHERE hidden=1")}
        for i, r in enumerate(rest):
            for p in json.loads(r["not_people"] or "[]"):
                if p in ids:
                    best[i, ids.index(p)] = -1
        order = np.argsort(-best.max(axis=1))
        for i in order:  # surest first: a person is in a photo once
            top = np.argsort(-best[i])[:2]
            score, person = float(best[i, top[0]]), ids[top[0]]
            if score < ASK:
                break
            lead = score - (float(best[i, top[1]]) if len(top) > 1 else -1)
            if (rest[i]["photo_id"], person) in taken:
                continue
            sure = score >= SURE and lead >= CLEAR
            if not sure and person in hidden:
                continue
            taken.add((rest[i]["photo_id"], person))
            db.execute("UPDATE faces SET person=?, how=? WHERE id=?", (person, "auto" if sure else "maybe", rest[i]["id"]))
    write_names(db)


def write_names(db):
    """photos.people_auto: matched names, left to right, without those already typed."""
    typed = {r["id"]: r["people"] for r in db.execute("SELECT id, people FROM photos WHERE people IS NOT NULL")}
    count = dict(tuple(r) for r in db.execute("SELECT photo_id, COUNT(*) FROM faces GROUP BY photo_id"))
    out = {}
    for r in db.execute("SELECT f.photo_id, p.name FROM faces f JOIN people p ON p.id=f.person "
                        "WHERE p.hidden=0 AND f.how IN ('auto', 'group', 'yes') ORDER BY f.x + f.w / 2"):
        have = [n.lower() for n in names(typed.get(r["photo_id"]))]
        if r["name"].lower() in have or len(have) >= count[r["photo_id"]]:
            continue
        if r["name"] not in out.setdefault(r["photo_id"], []):
            out[r["photo_id"]].append(r["name"])
    old = dict(tuple(r) for r in db.execute("SELECT id, people_auto FROM photos WHERE people_auto IS NOT NULL"))
    new = {k: ", ".join(v) for k, v in out.items() if v}
    db.executemany("UPDATE photos SET people_auto=? WHERE id=?",
                   [(new.get(k), k) for k in set(old) | set(new) if old.get(k) != new.get(k)])


def group(db):
    """Put faces nobody has named into groups that look like one person. Two faces in the same
    photo are never one person."""
    import numpy as np
    db.execute("UPDATE faces SET grp=NULL WHERE person IS NULL OR how IN ('auto', 'maybe')")
    rows = db.execute("SELECT f.id, f.photo_id, f.vec FROM faces f JOIN photos p ON p.id=f.photo_id "
                      "WHERE f.person IS NULL AND f.px >= ? AND p.trashed_at IS NULL ORDER BY f.px DESC", (MIN_FACE,)).fetchall()
    if len(rows) < 2:
        return
    for members in cluster(_vectors(rows), [r["photo_id"] for r in rows]):
        gid = min(rows[i]["id"] for i in members)
        db.executemany("UPDATE faces SET grp=? WHERE id=?", [(gid, rows[i]["id"]) for i in members])


def cluster(V, photos):
    """Average-link grouping: join the two most alike groups until none are alike enough.
    The dot product of two groups' summed vectors, over both sizes, is their average likeness."""
    import heapq
    import numpy as np
    n = len(V)
    total, size = V.copy(), np.ones(n)
    members, inside = [[i] for i in range(n)], [{p} for p in photos]
    alive, version = np.ones(n, bool), [0] * n
    heap = []

    def push(i, sims, only=None):
        sims[~alive] = -1
        sims[i] = -1
        for j in np.where(sims >= GROUP_AT)[0]:
            if (only is None or j > i) and inside[i].isdisjoint(inside[j]):
                heapq.heappush(heap, (-float(sims[j]), i, int(j), version[i], version[int(j)]))

    for start in range(0, n, 1000):
        block = V[start:start + 1000] @ V.T
        for k in range(len(block)):
            push(start + k, block[k], only="later")
    while heap:
        _, i, j, vi, vj = heapq.heappop(heap)
        if not (alive[i] and alive[j]) or version[i] != vi or version[j] != vj:
            continue
        total[i] += total[j]
        size[i] += size[j]
        members[i] += members[j]
        inside[i] |= inside[j]
        alive[j] = False
        version[i] += 1
        push(i, (total @ total[i]) / (size * size[i]))
    return [m for m, a in zip(members, alive) if a and len(m) >= MIN_GROUP]


# ---------------------------------------------------------------- your answers

def answer(db, path, body):
    """One click on the Faces page or on a photo's suggested names. Returns False if it makes no sense."""
    setup(db)
    ids = [int(i) for i in body.get("faces") or []]
    marks = ", ".join("?" for _ in ids)
    clean = lambda s: " ".join((s or "").replace(",", " ").split())[:100]
    if path == "/api/faces/name" and ids and clean(body.get("name")):
        _give(db, ids, person_id(db, clean(body["name"])), "group")
    elif path == "/api/faces/hide" and ids:
        _give(db, ids, db.execute("INSERT INTO people (name, hidden) VALUES ('', 1)").lastrowid, "group")
    elif path == "/api/faces/later" and ids:
        db.execute(f"UPDATE faces SET later=later+1 WHERE id IN ({marks})", ids)
        return True
    elif path in ("/api/faces/yes", "/api/faces/no") and ids:
        for f in db.execute(f"SELECT id, person FROM faces WHERE person IS NOT NULL AND id IN ({marks})", ids).fetchall():
            if path.endswith("yes"):
                db.execute("UPDATE faces SET how='yes' WHERE id=?", (f["id"],))
            else:
                _not(db, f["id"], f["person"])
    elif path == "/api/faces/forget":
        # the name comes off every suggestion; names you typed yourself stay as you typed them
        who = int(body.get("person") or 0)
        db.execute("UPDATE people SET hidden=1 WHERE id=?", (who,))
    elif path in ("/api/people/right", "/api/people/wrong"):
        row = db.execute("SELECT people, people_auto FROM photos WHERE id=?", (body.get("id"),)).fetchone()
        name = clean(body.get("name"))
        if not row or name.lower() not in [n.lower() for n in names(row["people_auto"])]:
            return False
        f = db.execute("SELECT f.id, f.person FROM faces f JOIN people p ON p.id=f.person WHERE f.photo_id=? "
                       "AND f.how IN ('auto', 'group', 'yes') AND p.hidden=0 AND lower(p.name)=lower(?)", (body["id"], name)).fetchone()
        if f and path.endswith("wrong"):
            _not(db, f["id"], f["person"])
        elif f:
            db.execute("UPDATE faces SET how='yes' WHERE id=?", (f["id"],))
            db.execute("UPDATE photos SET people=? WHERE id=?",
                       (in_order(db, body["id"], names(row["people"]) + [name]), body["id"]))
    else:
        return False
    match(db)
    return True


def _give(db, ids, person, how):
    gid = min(ids)
    db.executemany("UPDATE faces SET person=?, how=?, grp=? WHERE id=?", [(person, how, gid, i) for i in ids])


def _not(db, face, person):
    old = json.loads(db.execute("SELECT not_people FROM faces WHERE id=?", (face,)).fetchone()[0] or "[]")
    db.execute("UPDATE faces SET person=NULL, how=NULL, grp=NULL, not_people=? WHERE id=?",
               (json.dumps(sorted(set(old) | {person})), face))


def in_order(db, photo_id, all_names):
    """Left to right when we know where everyone stands; otherwise the new name goes last."""
    at = {r["name"].lower(): r["x"] for r in db.execute(
        "SELECT p.name, f.x + f.w / 2 AS x FROM faces f JOIN people p ON p.id=f.person WHERE f.photo_id=? "
        "AND p.hidden=0 AND f.how != 'maybe'", (photo_id,))}
    if all(n.lower() in at for n in all_names):
        all_names = sorted(all_names, key=lambda n: at[n.lower()])
    return ", ".join(all_names)


def erase(db):
    """Remove every face, group and suggested name. Names typed by a person stay."""
    for t in ("faces", "people", "face_scans"):
        db.execute(f"DROP TABLE IF EXISTS {t}")
    db.execute("UPDATE photos SET people_auto=NULL")
    db.commit()
    db.execute("VACUUM")
    print("faces: all face data and suggested names erased; typed names kept")


# ---------------------------------------------------------------- the page

def thumb(db, face_id):
    """One face, cut out of the library's copy of the photo."""
    from PIL import Image
    r = db.execute("SELECT f.*, p.local_path FROM faces f JOIN photos p ON p.id=f.photo_id WHERE f.id=?", (face_id,)).fetchone()
    if not r or not r["local_path"] or not pathlib.Path(r["local_path"]).is_file():
        return None
    img = Image.open(r["local_path"])
    W, H = img.size
    cx, cy, half = (r["x"] + r["w"] / 2) * W, (r["y"] + r["h"] / 2) * H, max(r["w"] * W, r["h"] * H) * 0.8
    out = io.BytesIO()
    img.crop((int(cx - half), int(cy - half), int(cx + half), int(cy + half))).convert("RGB").resize((160, 160)).save(out, "JPEG", quality=85)
    return out.getvalue()


def render(db):
    esc = lambda x: html.escape(str(x) if x is not None else "")
    setup(db)
    people = db.execute("SELECT * FROM people WHERE hidden=0 ORDER BY name COLLATE NOCASE").fetchall()
    who = {p["id"]: p["name"] for p in people}
    groups = {}
    for r in db.execute("SELECT f.id, f.grp, f.later, f.photo_id, f.vec FROM faces f JOIN photos p ON p.id=f.photo_id "
                        "WHERE f.grp IS NOT NULL AND f.person IS NULL AND p.trashed_at IS NULL ORDER BY f.px DESC"):
        groups.setdefault(r["grp"], []).append(r)
    asked = sorted((g for g in groups.values() if len(g) >= MIN_GROUP), key=lambda g: (g[0]["later"], -len(g), g[0]["id"]))
    asked[:PER_PAGE] = [_odd_ones_first(g) for g in asked[:PER_PAGE]]
    guess = _guesses(db, asked[:PER_PAGE], who)
    face = lambda r, cls="": f'<img class="{cls}" loading="lazy" data-id="{r["id"]}" src="/face/{r["id"]}.jpg" alt="face">'
    cards = []
    for g, hint in zip(asked[:PER_PAGE], guess):
        more = f'<button class="more">Show all {len(g)}</button>' if len(g) > 16 else ""
        cards.append(
            f'<section class="g"><h3>{len(g)} photos</h3><div class="row">'
            + "".join(face(r, "" if i < 16 else "x") for i, r in enumerate(g)) + f'</div>{more}'
            + f'<form><input list="known" aria-label="Who is this?" placeholder="Who is this?">'
            f'<button>Save name</button><button type="button" data-a="later">Not now</button>'
            f'<button type="button" data-a="hide">Never name this person</button>'
            + (f'<small>Could be <button type="button" class="hint">{esc(hint)}</button></small>' if hint else "") + '</form></section>')
    maybes = db.execute("SELECT f.id, f.person FROM faces f JOIN people p ON p.id=f.person JOIN photos o ON o.id=f.photo_id "
                        "WHERE f.how='maybe' AND p.hidden=0 AND o.trashed_at IS NULL ORDER BY p.name COLLATE NOCASE, f.px DESC").fetchall()
    asks = "".join(f'<div class="ask">{face(r)}<p>Is this <b>{esc(who[r["person"]])}</b>?</p>'
                   f'<button data-y="yes">Yes</button> <button data-y="no">No</button></div>' for r in maybes[:60])
    count = {}
    for r in db.execute("SELECT people, people_auto FROM photos WHERE trashed_at IS NULL AND (people IS NOT NULL OR people_auto IS NOT NULL)"):
        for n in {x.lower() for x in names(r["people"]) + names(r["people_auto"])}:
            count[n] = count.get(n, 0) + 1
    known = "".join(f'<li><a href="/?person={esc(urllib.request.quote(p["name"]))}">{esc(p["name"])}</a> · {count.get(p["name"].lower(), 0)} photos '
                    f'<button data-forget="{p["id"]}" data-name="{esc(p["name"])}">Stop matching</button></li>' for p in people)
    scanned = db.execute("SELECT COUNT(*) FROM face_scans").fetchone()[0]
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Photo Library · Faces</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>:root{{--bg:#fafafa;--card:#fff;--line:#ddd;--ink:#222;--soft:#555;--warn:#a33;--ok:#1d6b3a}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161616;--card:#222;--line:#333;--ink:#ddd;--soft:#aaa;--warn:#e88;--ok:#7c7}}}}
body{{font:14px system-ui;margin:16px;background:var(--bg);color:var(--ink)}}a{{color:inherit}}small,.soft{{color:var(--soft)}}
.g{{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:10px;margin:10px 0}}h3{{margin:0 0 6px;font-size:14px}}
.row{{display:flex;flex-wrap:wrap;gap:6px}}.g img{{width:88px;height:88px;border-radius:4px;cursor:pointer}}.g img.x{{display:none}}.g.all img.x{{display:block}}
.g img.out{{opacity:.25;outline:2px solid var(--warn)}}form{{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:8px}}
input{{font:14px system-ui;padding:4px 6px;min-width:220px;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:4px}}
button{{cursor:pointer;font-size:13px}}.asks{{display:flex;flex-wrap:wrap;gap:10px}}.ask{{width:140px;text-align:center;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:8px}}
.ask img{{width:120px;height:120px;border-radius:4px}}.ask p{{margin:4px 0}}.busy{{opacity:.5;pointer-events:none}}li{{margin:4px 0}}</style></head><body>
<p><a href="/">← Library</a></p><h2>Faces</h2>
<p>Name a face once, and the app suggests that name on the other photos of that person. In each group, the first four faces are typical and the ones after them are the least alike: click any that is someone else to leave it out before you save.
<span class="soft">This runs on your computer; no face or name is sent anywhere. {scanned} photos looked at.</span></p>
<datalist id="known">{"".join(f'<option value="{esc(p["name"])}">' for p in people)}</datalist>
<h2>Who is this? <small>{len(asked)} groups, most photos first; one person can have more than one</small></h2>
{"".join(cards) or '<p class="soft">Nobody to name. New faces appear after the next run of <code>faces</code>.</p>'}
{f'<h2>Is this right? <small>{len(maybes)} to check</small></h2><div class="asks">{asks}</div>' if maybes else ""}
<h2>People you have named</h2><ul>{known or '<li class="soft">None yet.</li>'}</ul>
<script>
if(sessionStorage.facesY){{scrollTo(0,+sessionStorage.facesY);delete sessionStorage.facesY}}
const post=(path,body,el)=>{{el.classList.add('busy');return fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}})
 .then(async r=>{{if(!r.ok)throw new Error(await r.text())}}).catch(e=>{{el.classList.remove('busy');alert('Not saved: '+e.message);throw e}})}};
const again=()=>{{sessionStorage.facesY=scrollY;location.reload()}};
document.querySelectorAll('.g').forEach(g=>{{const F=()=>[...g.querySelectorAll('img:not(.out)')].map(i=>+i.dataset.id);
 g.querySelectorAll('img').forEach(i=>i.onclick=()=>i.classList.toggle('out'));
 const h=g.querySelector('.hint');if(h)h.onclick=()=>{{g.querySelector('input').value=h.textContent;g.querySelector('input').focus()}};
 const m=g.querySelector('.more');if(m)m.onclick=()=>{{g.classList.add('all');m.remove()}};
 g.querySelector('form').onsubmit=e=>{{e.preventDefault();const n=g.querySelector('input').value.trim();
  if(!n||!F().length)return;post('/api/faces/name',{{faces:F(),name:n}},g).then(again)}};
 g.querySelectorAll('button[data-a]').forEach(b=>b.onclick=()=>{{if(b.dataset.a=='hide'&&!confirm('Never ask about this person or put a name on them?'))return;
  if(F().length)post('/api/faces/'+b.dataset.a,{{faces:F()}},g).then(again)}})}});
document.querySelectorAll('.ask button').forEach(b=>b.onclick=()=>{{const a=b.closest('.ask');
 post('/api/faces/'+b.dataset.y,{{faces:[+a.querySelector('img').dataset.id]}},a).then(()=>a.remove())}});
document.querySelectorAll('[data-forget]').forEach(b=>b.onclick=()=>{{
 if(confirm('Stop matching '+b.dataset.name+'? Suggested names come off every photo, and the app will not ask about them again. Names you typed stay.'))
  post('/api/faces/forget',{{person:+b.dataset.forget}},b).then(again)}});
</script></body></html>"""


def _odd_ones_first(g):
    """Four typical faces, then the least alike, so a wrong face is seen without opening them all."""
    V = _vectors(g)
    order = [int(i) for i in (-(V @ V.mean(axis=0))).argsort()]
    return [g[i] for i in order[:4] + order[4:][::-1]]


def _guesses(db, groups, who):
    """For a group not named yet, the named person it most looks like, if any comes close."""
    known = [r for r in db.execute("SELECT person, vec FROM faces WHERE how IN ('typed', 'yes', 'group') AND px >= ?", (MIN_FACE,))
             if r["person"] in who]
    if not groups or not known:
        return [""] * len(groups)
    import numpy as np
    by = {}
    for i, r in enumerate(known):
        by.setdefault(r["person"], []).append(i)
    V, ids = _vectors(known), list(by)
    P = _unit(np.stack([V[by[p]].mean(axis=0) for p in ids]))
    out = []
    for g in groups:
        s = P @ _unit(_vectors(g).mean(axis=0))
        out.append(who[ids[int(s.argmax())]] if s.max() >= SURE else "")
    return out
