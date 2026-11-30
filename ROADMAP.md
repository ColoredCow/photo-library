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
| 2 | Connectors and storage behind one interface | Drive and Chat are plug-ins with one shape; adding a source means one new file; storage can be local copies or Drive links | Next |
| 3 | Measurement | Each run records cost, speed and model per photo; the app shows counts; publishing a photo is recorded | |
| 4 | Public culture gallery | A "public" mark with consent, and a static gallery page anyone can publish | |
| 5 | Hosted | Runs inside a company's Google sign-in at no cost, showing Drive links instead of local copies | |
| 6 | Open to other companies | Another company runs it on its own photos, on a paid Gemini key | |

## Ideas

Unsorted. Anything thought of between sessions goes here first.

- Turn the reshoot advice and space fixes across many photos into one shoot brief and one fix list per office.
- Copy Chat photos worth keeping into a shared Drive folder, so every photo has a link.
- Move filtering to the server once a library passes a few thousand photos.

## Log

- **30 Nov 2026.** Moved out of ColoredCow's internal repo into this public one. Company specifics (categories, places, guardrails, sign-off label) moved from the script into the brand file; `brand.example.json` describes a made-up company. Before this, the same day: brand tags, the buyer standard with reshoot advice, the keep/reject/note app, paging, and photos waiting to be re-tagged kept visible.
