# Roadmap

Built slowly, one step at a time, by ColoredCow's CEO and Claude. This file is how each session knows where the last one stopped.

## The first rule

**Every step ships something another company can use the same day.** Not perfect, but complete: it runs from a fresh clone with the README alone, and it leaves nothing half-built behind. A step that cannot meet this is split until it can.

## Where it is going

- An application any company like ours can use to find, sort and publish its own photos.
- A module of the Agentic Portal: software for companies like ours to run themselves.
- Two views: an internal library (names, filters, notes, decisions) and a public culture gallery, kept current through an editorial step.
- Connectors to the tools companies already use (Google Drive and Chat first), easy to add.
- Measurement built in from the start: what tagging costs and how fast it runs, how the library is used, and how many photos actually get published.
- Hosted, reading photos by link rather than keeping copies.

## Steps

| # | Step | Done when | Status |
|---|---|---|---|
| 1 | Public repo, company-neutral | A fresh clone runs for any company from the README; everything about one company sits in `brand.json` and `config.json` | Done, 30 Nov 2026 |
| 1a | People, typed by hand | Each photo has a People box; names are found by search, a person filter, `export` and `notes`; no face recognition, and names never go to Gemini | Done, 23 Dec 2026 |
| 1b | Faces, named once | Opt-in: a Faces page asks who each face is, and the name is suggested on that person's other photos; runs on your own computer, typed names are never changed, and all face data can be erased | Done, 23 Dec 2026 |
| 2 | Connectors and storage behind one interface | Drive and Chat are plug-ins in the same shape the portal's other modules use for their sources (`poll(since)` returns signals); adding a source means one new file; storage can be local copies or Drive links | Next |
| 3 | Measurement | Each run records cost, speed and model per photo; the app shows counts; publishing a photo is recorded | |
| 4 | Public culture gallery | A "public" mark with consent, and a static gallery page anyone can publish | |
| 5 | Hosted | Runs inside a company's Google sign-in at no cost, showing Drive links instead of local copies | |
| 6 | Open to other companies | Another company runs it on its own photos, on a paid Gemini key | |

## Ideas

Unsorted. Anything thought of between sessions goes here first.

- Turn the reshoot advice and space fixes across many photos into one shoot brief and one fix list per office.
- Copy Chat photos worth keeping into a shared Drive folder, so every photo has a link.
- Move filtering to the server once a library passes a few thousand photos.
- Stop a run on a lost network instead of marking every photo failed (on 8–10 Dec the Mac woke before its Wi-Fi and 3,032 photos were marked failed; they retry, but the run should have waited or stopped).

## Log

- **23 Dec 2026, later.** The Faces page (`faces.py`), opt-in: replaces typing names photo by photo, and reverses that morning's "no face matching". Local models (OpenCV's YuNet and SFace), not Gemini, so no face leaves the computer. Tried on 7,211 photos: 23,329 faces; on faces it had not seen, it found 93% of the right ones. One example face per person was not enough (it pulled in lookalikes), so nothing is matched until there are five.
- **23 Dec 2026.** A People box on every photo: names typed by hand, left to right, saved like notes, searchable, with a filter by person, and included in `export` and `notes`. No face recognition or matching. Step 2 is still next.
- **10 Dec 2026.** Became the second module of ColoredCow's Agentic Portal, after the Work Ledger: its sources will share one connector shape with the portal's other modules. 4,319 of 7,751 photos tagged in eleven days on the free tier; none kept, rejected or noted yet. The daily run now waits for the network before starting.
- **30 Nov 2026.** Moved out of ColoredCow's internal repo into this public one. Company specifics (categories, places, guardrails, sign-off label) moved from the script into the brand file; `brand.example.json` describes a made-up company. Before this, the same day: brand tags, the buyer standard with reshoot advice, the keep/reject/note app, paging, and photos waiting to be re-tagged kept visible.
