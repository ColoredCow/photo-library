# Photo Library

Your company already has the photos its website, careers page and posts need. They are scattered across Google Drive folders and Google Chat spaces, years deep, and nobody has time to look through them. So pages end up with stock images that show nobody real.

Photo Library finds those photos and has Gemini read each one against what your company is about: which of your stories it could illustrate, who it speaks to, where it could go, what must keep it out, and whether it meets the standard your buyers expect. When a photo falls short, it says how to reshoot it and what to fix in the space. You then go through the library in a small local app: keep, reject, write a note on any photo, and type in who is in it.

It reads only. Nothing in Drive or Chat is moved, copied, shared or deleted, unless you turn on one opt-in button for clearing spare copies out of Drive (see *Cleanup*).

Built by [ColoredCow](https://coloredcow.com), which runs it on its own photos. It is early and plain, but complete: you can run it for your company today. Where it is going is in [ROADMAP.md](ROADMAP.md).

## How it works

1. **`scan`** lists every image in the Drive folders and Chat spaces you point it at, reading details only.
2. **`tag`** downloads each new image, shrinks it to 1600px, and asks Gemini to fill in the tags your brand file defines. Exact and near duplicates are tagged once.
3. **`serve`** opens the library at http://localhost:8765: filter by story, audience, surface, category, person, fit and buyer standard; keep, reject or note any photo; name the people in it; read the reshoot advice.
4. **`similar`** groups exact copies and near-identical shots (the same moment, a pose apart) and looks up who owns each spare Drive copy and how big it is. The app's **Cleanup** page shows each group with the copy to keep, the best one unless you marked another Keep.
5. **`export`** writes `catalog.csv`; **`gallery`** writes a read-only `gallery.html` snapshot; **`notes`** prints every photo you kept, rejected, noted or named people in, with its path, so an AI assistant can read your notes beside the images.

Everything about your company lives in one file, `brand.json`: who you are, your photo categories and places, your content pillars and stories, audiences, surfaces, guardrails, and the standard buyer-facing images must meet. The script holds only method. Start from [`brand.example.json`](brand.example.json).

## Setup

**1. Install** (Python 3.9 or later):

```bash
pip3 install -r requirements.txt
```

**2. A Google Cloud project.** In it, enable the **Google Drive API**, the **Google Chat API** and the **Generative Language API**. The Chat API needs a Chat app configured before it answers any call: under *Google Chat API → Configuration*, give it a name, an avatar URL and a description, and leave it visible to no one.

**3. A Gemini API key** from aistudio.google.com, created in that project. Save it to a file only you can read:

```bash
(umask 077; mkdir -p ~/.config/photo-library; pbpaste > ~/.config/photo-library/gemini_key)
```

`GEMINI_API_KEY` in the shell works too and wins.

**4. Sign-in.** Create an OAuth client of type *Desktop app* in the project, save its JSON as `~/.config/photo-library/client_secret.json`, and set the OAuth consent screen to *Internal* if you are on Google Workspace. The first run opens a browser to sign in. It then reads what you can read: your Drive, shared drives you belong to, and Chat spaces you are in.

To read across an organisation instead, a Workspace admin can create a service account with domain-wide delegation for the scopes `drive.readonly`, `chat.spaces.readonly` and `chat.messages.readonly`; set `"mode": "service_account"` and list under `users` only the people who agreed.

**5. Config and brand.**

```bash
cp config.example.json config.json
```

```bash
cp brand.example.json brand.json
```

Describe your company in `brand.json`. In `config.json`, `folder_ids` and `shared_drive_ids` choose the Drive folders (a folder ID is the last part of its URL), `space_ids` the Chat spaces (`spaces/AAAA...`), `exclude_folder_ids` skips subfolders, `since` skips older images, and `chat.image_types` keeps screenshots out. `tag_last` puts busy places at the back of the queue. `gemini_model` is a list tried in order, so a busy or retired model hands over to the next. Both files are ignored by git.

## Running

Try twenty first:

```bash
python3 photo_library.py run --limit 20 --sample
```

```bash
python3 photo_library.py serve
```

Then run `python3 photo_library.py run` daily (cron or launchd) until the backlog clears; it is incremental and stops cleanly when the day's free limit is used.

## People

Each photo has a **People** box. Type the names from left to right, separated by commas, and press Enter or click away; "saved" appears under the note box. The search box then finds the photo by any name, and the **all people** menu filters to one person. Clear the box to remove the names. Spell a person the same way each time (capitals don't matter), because each spelling is its own entry in the menu.

Names are never sent to Gemini. They stay in your library folder: in `catalog.db`, and in the `catalog.csv` and `gallery.html` made from it, so check those two before you share them.

## Faces

Typing names on thousands of photos is slow. The Faces page (http://localhost:8765/faces) shows you each face once: name it, and the app suggests that name on the other photos of that person. It is off until you turn it on, because matching faces is a bigger step than storing photos. **Decide first whether your people should be told or asked; in many places the law says they must be.**

```bash
pip3 install -r requirements-faces.txt
```

Set `"face_matching": true` in `config.json`, then look for faces. The first run downloads two small open-source models from OpenCV (39 MB, checked against the published checksums) and takes roughly ten minutes for 7,000 photos; after that only new photos are looked at, and `run` does it for you.

```bash
python3 photo_library.py faces
```

- **Who is this?** Groups of faces that look like one person, most photos first. Click any face that is someone else to leave it out, type the name, save. One person can have several groups; give them the same name. **Not now** moves a group to the end. **Never name this person** stops the app asking about someone or naming them; use it for children, guests and anyone who asks.
- **Is this right?** Likely matches the app is not sure of. It learns from each Yes and No.
- **On the library page**, matched names show as *Suggested*, apart from the names in the People box: ✓ moves a name into the box, ✕ removes it for good. Search, the person menu, `export` (column `people_auto`) and `notes` include suggestions. A name you typed is never changed.
- **Stop matching** takes a person's suggested names off every photo. `python3 photo_library.py faces --erase` deletes all face data and every suggestion, and keeps the names you typed or confirmed.

Everything runs on your computer: no face, and nothing computed from one, is sent anywhere. It does make mistakes, mostly with side views, blur and people who look alike, so check a suggested name before you publish it. Nothing is matched to a person until the app has five faces of them, and faces under 45 pixels are left alone.

## Cleanup

The Cleanup page (http://localhost:8765/cleanup) lists every group of copies and near-identical shots, biggest savings first. One photo in each group is kept: the one you marked **Keep**, otherwise the one Gemini read best, Drive over Chat when they tie. **Keep this too** protects a photo that is a different picture after all.

To bin spares from the page, set `"allow_drive_trash": true` in `config.json`. The first time you click a bin button, Google's approval page opens in your browser to add write access to Drive; approve it and the photo is binned. (Or approve beforehand with `python3 photo_library.py signin`.)

The library page gets the same powers, so you can act where you see a photo. Every Drive photo has a **Bin** button (it asks first when no better copy is kept), and a select box: tick photos that are the same picture, then **Same picture** groups them, or **Same picture: keep one, bin the rest** groups them and bins the selected copies you own. The one you marked ★ Keep is kept, otherwise the best. Groups you make are remembered through every later `similar` run.

On the Cleanup page, each spare gets a **Move to Drive bin** button. Nothing is binned until you click, the kept photo can never be binned, and binned files stay in Drive's bin for 30 days: **Undo** on the page, or restore in Drive. Only files you can bin get a button. Files other people own are listed by owner, because only they can bin them, and Chat photos stay, because only their sender can remove them. Similarity is judged on a 256-bit difference hash; `similar_max_distance` (default 40) sets how alike two photos must be, and above about 40 unrelated photos start to pair.

## Privacy

These are photos of your people. Six rules are worth keeping:

1. **On Gemini's free tier, Google may use what you send to improve its products.** Point the free tier only at photos already meant to be seen: event, office and offsite folders, and team spaces where photos are shared. For anything more private, link billing to the Cloud project first; paid use is not used for training.
2. **Individual Drives only with the person's yes.** Direct messages stay off (`include_dms: false`).
3. **The library stays out of git.** It lives in `library_dir`, outside the repo.
4. **Faces mean consent before publishing.** The app marks photos with recognisable faces. Gemini's flags are a first filter, not clearance.
5. **A name on a photo is not consent.** The People box records who is in it, so you know whom to ask.
6. **Face data is sensitive.** The Faces page is off by default. If you turn it on, `catalog.db` holds numbers that can recognise your people: keep it on your computer, and use `faces --erase` when you no longer need it.

## Cost

Nothing on the free tier: a Cloud project with no billing account cannot be charged, and hitting a limit only pauses the run. Free limits are per model and per day, and small for the best model (20 a day for Gemini 3.6 Flash in November 2026), so the default model list falls back to Flash-Lite models with their own limits. A few thousand photos take a few weeks on the free tier.

## Contributing

Issues and pull requests are welcome. Read [ROADMAP.md](ROADMAP.md) first: every step there is meant to leave the app usable by someone else the day it lands.

MIT licensed.
