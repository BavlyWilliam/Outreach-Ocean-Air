# Lead discovery: sources, limits and costs

Discovery finds **candidates**: a company, its own website, where it was found (source URLs) and why it may fit. It never reads the candidates' websites, never writes or sends messages and never creates Gmail drafts. **Research** (Companies page, or `python -m app.cli research`) then reads each candidate's own website and verifies it. A company found by automatic discovery cannot get a first-contact message until research has run on it (the `not_researched` check blocks the draft).

```
Lead discovery  ──►  candidates (company + own website + evidence + reason)
                         │   duplicates by domain are merged, OTAs/directories/social skipped,
                         │   do-not-contact domains skipped
                         ▼
Research (separate step) ──► reads up to 5 pages of their own site (robots.txt respected)
                         ▼
Score + product match ──► Draft ──► checks ──► human approval ──► Gmail draft ──► you send
```

## The four sources

| Source | Needs | Billing | What one search costs | Good for |
|---|---|---|---|---|
| **OpenStreetMap** | Nothing | No | Free (public Overpass servers; keep volume modest) | Travel agencies, tour operators, 4-5★ hotels by city |
| **Google Search via Gemini** | `GEMINI_API_KEY`, plus `DISCOVERY_GEMINI_SEARCH_ENABLED=true`. Needs billing: on the free tier Gemini 3 models cannot search and Gemini 2.5 is closed to new users (2026-12-20); Live models under trial | Optional | One Gemini prompt that may run several Google searches. Free tier: Gemini 2.5 Flash and Flash-Lite, up to 500 searched prompts a day together. Paid project: Gemini 3 models, 5,000 grounded prompts a month free, then $14 per 1,000 search queries. The app tries `GEMINI_SEARCH_MODELS` in order (default `gemini-3.5-flash-lite, gemini-3.1-flash-lite, gemini-2.5-flash-lite, gemini-2.5-flash`): a model that answers "quota 0", "limit reached" or "not found" is paused on its own and the next one searches; the source pauses only when every model is at its limit, until the first one is free again | Any company type, searched in the prospect's language |
| **Google Places API** | `GOOGLE_PLACES_API_KEY`, a Cloud **billing account**, plus `DISCOVERY_PLACES_ENABLED=true` | Yes | One Text Search request with the website field (Enterprise SKU): 1,000 a month free, then $35 per 1,000 | Businesses by type and city, with website |
| **CSV import / Add manually** | Nothing | No | Free | Trade-fair exhibitor lists, association members, contacts you collected |

Prices as published by Google on 2026-12-05; check the Gemini API and Google Maps Platform pricing pages before raising limits. The **Search sources** panel on the Lead discovery page (or `python -m app.cli discovery-status`) shows, for each source, whether it needs a key and billing, whether the key is set, today's and this month's usage against the limits, and whether it can run right now.

## How quotas and costs are protected

All of this is enforced in `app/discovery_guard.py` (Python, not the UI), so the app and the command line behave the same.

| Protection | Default | Setting in `.env` |
|---|---|---|
| Billed sources are off until switched on (a key alone is not enough) | off | `DISCOVERY_GEMINI_SEARCH_ENABLED`, `DISCOVERY_PLACES_ENABLED` |
| Small result sizes: at most this many companies per search | 20 (defaults per search: OSM 10, Gemini 5, Places 10) | `DISCOVERY_MAX_RESULTS` (3-60) |
| Pause between two requests to the same source | 15 s | `DISCOVERY_MIN_INTERVAL_SECONDS` |
| One search per source at a time (no concurrent Gemini searches, even from two browser tabs or two people) | always | — |
| Daily request limits (UTC day) | OSM 40, Gemini 10, Places 20 | `DISCOVERY_OSM_DAILY_LIMIT`, `DISCOVERY_GEMINI_DAILY_LIMIT`, `DISCOVERY_PLACES_DAILY_LIMIT` |
| Monthly limits, set **below Google's free allowance** | Gemini 4,000 searches, Places 900 requests | `DISCOVERY_GEMINI_MONTHLY_QUERY_LIMIT`, `DISCOVERY_PLACES_MONTHLY_LIMIT` |
| An identical Google search within N days is refused (its candidates are already saved) unless you tick *Run again anyway* / `--force` | 7 days | `DISCOVERY_REPEAT_DAYS` (0 = off) |
| Identical OpenStreetMap queries are answered from a local cache (works even when OSM is paused or at its limit) | 7 days | `DISCOVERY_OSM_CACHE_DAYS` (0 = off) |

**Paid usage needs your explicit decision.** The monthly defaults stay under the free allowance. Raising a monthly limit above it (Gemini 5,000, Places 1,000) is the decision to allow paid usage; the status panel then warns *"paid usage possible"*. For Gemini the app counts the Google searches each prompt actually ran (Gemini's `webSearchQueries` metadata). That is never fewer than the prompts Google counts for the free allowance, so the 4,000 default keeps you inside it. A search that starts just under the monthly limit can go over it by the few searches that one prompt runs.

**Quota and rate-limit errors (HTTP 429) are never retried.**

| Provider answer | What the app does |
|---|---|
| Daily quota used up (`...PerDay...`) | Pauses the source until 08:00 UTC (after Google's midnight-Pacific reset). Every later attempt is refused without contacting Google |
| Quota 0 (`limit: 0`, typical of grounding on the free tier) | Says billing is needed; pauses until 08:00 UTC |
| Per-minute rate limit | Pauses for the delay Google gives (at least 30 s) |
| HTTP 403 (API not enabled, billing disabled, key restricted) | Shows Google's message; pauses until 08:00 UTC |
| HTTP 500/503 (temporary) | One retry after 10 s, then reports the error (no pause) |
| OpenStreetMap busy (429/502/503/504) | One retry per server after 15 s, then the next mirror; if all are busy, OSM rests 3 minutes |

After fixing the cause (for example enabling billing), the **owner** can clear a pause: *Search sources → Clear the pause*, or `python -m app.cli discovery-status --clear gemini_search`. Each pause and clearance is in the audit log.

## Candidates: own website, evidence, duplicates

* **Own website only.** A result is kept only with its own website. Skipped (counted as *skipped* on the run): social profiles (LinkedIn, Instagram, Facebook, TikTok, X, YouTube), online travel agencies and marketplaces, review sites, directories and link-in-bio pages (`config/discovery.yaml`, plus a built-in list), Places results without a website or not operational, and domains on the do-not-contact list.
* **De-duplication by company domain.** `https://www.Viajes-Sol.es/contacto`, `es.viajessol.es` and `m.viajessol.es` are one company: `viajessol.es` (language and device subdomains are folded; `.com.mx`-style country domains are respected). Seeing a known company again adds a sighting, never a second company.
* **Evidence kept for every sighting** (`company_sources`): the source, all source URLs (Gemini: the pages it found the company on; OSM: the OpenStreetMap object; Places: the website Google lists), the reason it may fit, and whether it was new or already known. *Lead discovery → Candidates found by a search* shows them per run; the CLI prints them after each search.
* **Retention** (unchanged): Google Places details other than the place id are cleared after 30 days (`python -m app.cli purge-places`, which also clears expired OSM cache entries). Gemini grounded results are never cached; the Google Search suggestions are stored with the run and shown, as Google requires.

To exclude more sites, add them to `config/discovery.yaml` (`excluded_domains` for exact domains, `excluded_brands` for a brand on many country domains, e.g. `tripadvisor` covers tripadvisor.es and tripadvisor.com.mx).

## What discovery never does

* Never fetches or scrapes LinkedIn, Instagram, Facebook, TikTok or other social platforms (`app/web.py` refuses them outright).
* Never scrapes Google Search or Google Maps pages: Google data comes only through the Gemini API and the official Places API.
* Never reads a candidate's website: research does that, later, respecting robots.txt. If a site's robots.txt cannot be read because the server fails or does not answer, the site is treated as disallowed for that research run (RFC 9309); a missing robots.txt (404) allows reading.
* Never sends email, creates Gmail drafts or drafts messages. Approval, suppression and opt-out rules are unchanged.

## Setup

1. OpenStreetMap and CSV work with no setup.
2. Google Search via Gemini: billing on the Gemini key's Google project (docs/SETUP-GOOGLE.md §1), then in `.env`: `DISCOVERY_GEMINI_SEARCH_ENABLED=true`.
3. Google Places: Places API (New) enabled, a restricted key and a billing account (docs/SETUP-GOOGLE.md §2), then `GOOGLE_PLACES_API_KEY=...` and `DISCOVERY_PLACES_ENABLED=true`.
4. Restart the app (`streamlit run ui/streamlit_app.py`) and open **Lead discovery → Search sources** to check that each source says *Ready*.

**Strongly recommended for Google sources:** in the Google Cloud console, also set a **budget alert** and lower the API's own daily quota (*APIs & Services → Places API (New) / Generative Language API → Quotas*). The app's limits protect against this app; Google's quotas protect against everything else using the key.

**Google's terms for Search grounding.** The Gemini API additional terms (version effective 20 Nov 2025) restrict how grounded results may be used: no caching, no collecting the links programmatically into a database, and no using the links to choose pages to crawl. Storing companies found through grounded search and then researching their websites may conflict with those terms. Read the current terms (https://ai.google.dev/gemini-api/terms) and decide, with Ocean Air's legal adviser, before enabling this source in production. OpenStreetMap, CSV imports and the Places API do not have this restriction.

## Example searches

Command line (each asks for your app email and password):

```powershell
# What each source needs, costs and has used today / this month
python -m app.cli discovery-status

# OpenStreetMap (free): tour operators in Madrid, Spanish market, at most 10 new companies
python -m app.cli discover --source osm --type tour_operator --location Madrid --country ES --language es --market ES_LATAM --limit 10
# Italy: travel agencies in Milano. The city is matched on its local OR English name in
# OpenStreetMap; if one finds nothing, try the other (Milano / Milan, Ciudad de México).
# Checked live 2026-12-21: São Paulo 26, Buenos Aires 39, Roma 21, Dubai 29 agencies with a website.
python -m app.cli discover --source osm --type travel_agency --location Milano --country IT --language it --market IT
# UAE: 4-5 star hotels in Dubai
python -m app.cli discover --source osm --type hotel_resort --location Dubai --country AE --language en --market UAE

# Google Search via Gemini (billed, must be enabled): 5 DMCs in Mexico City
python -m app.cli discover --source gemini --type dmc --location "Ciudad de México" --language es --market ES_LATAM --limit 5
# Same search again within 7 days is refused; to spend another search on purpose:
python -m app.cli discover --source gemini --type dmc --location "Ciudad de México" --language es --force

# Google Places (billed, must be enabled): 10 travel agencies in Roma
python -m app.cli discover --source places --type travel_agency --location Roma --language it --region IT --market IT --limit 10

# CSV (free)
python -m app.cli import-leads fitur_2027.csv --label "FITUR 2027"

# Then verify the new candidates on their own websites
python -m app.cli research --pending 10
```

In the app: **Lead discovery** → the tab of the source (its banner says what it needs and whether it can run) → search → pick the run under *Candidates found by a search* → **Companies** → *Research*.

OpenStreetMap types: `travel_agency`, `tour_operator`, `dmc`, `corporate_travel` (all searched through OSM's travel-agency tags) and `hotel_resort` (4-5★ hotels). For concierge, events/MICE and cruise operators use Gemini, Places or CSV.

## Tests

```powershell
python -m pytest tests/test_discovery.py -v     # discovery only
python -m pytest                                # everything
```

No test touches the internet: `tests/conftest.py` switches off network access for the whole test run, and every provider (Gemini, Places, Overpass) is replaced by a fake. `tests/test_discovery.py` covers opt-in and keys, daily and monthly limits, Gemini search counting, result caps, pacing, one search at a time, repeated searches, every 429/403/503 case, the owner clearing a pause, the OSM cache and busy servers, evidence and reasons, domain de-duplication, exclusions, suppression, robots.txt, and that discovery code cannot send or draft.

## Ideas taken from other open-source projects

Licences checked on 2026-12-05 (Sellbird on 2026-12-06). **No code was copied**; the behaviour below was re-implemented in Ocean Air's own architecture.

| Project | Licence | Idea used here | Not used, and why |
|---|---|---|---|
| [OpenOutreach](https://github.com/eracle/OpenOutreach) | Apache-2.0 | Finding is free and spending is a separate, explicit opt-in with a stated cap; small default goal; a status view that says what is configured, blocked and counted without spending; every lead carries the written reason it fits, and (2026-12-06) the reason goes out with the lead: *Companies → Download … (CSV)* / `export-leads` (score breakdown, what they sell, evidence links); profile URLs are identifiers, never fetched | Its lead finding runs on a paid third-party data provider and a central contacts pool (and lives in a separate package, not in that repository); it sends email itself |
| [LeadForge](https://github.com/professai/leadforge) | MIT | Configurable list of directory/aggregator domains to skip; de-duplication by domain at discovery time; a pause between queries; seed lists (CSV) alongside searches | It scrapes google.com search result pages (against Google's terms), does not check robots.txt, and guesses personal email addresses from patterns |
| [OpenProspect](https://github.com/Bhanuteja005/openprospect) | MIT | Each search is done once (remembered, not repeated); a maximum number of searches per run; spacing calls and backing off on 429; a `doctor`-style health check; (2026-12-06) email reachability, done as a DNS lookup of the address's domain (does it exist, does it accept mail): a dead domain blocks the draft | Its business source scrapes Google Maps (we use the official Places API); we never connect to a prospect's mail server or send test emails |
| [Sellbird](https://github.com/ethanplusai/sellbird) | AGPL-3.0 | (2026-12-06) a *Today* page of what needs each person; one switch that stops all outreach; checks for template leftovers ([NAME]) and links to other websites | AGPL would bind Ocean Air's code; autopilot sending, LinkedIn automation with a personal login, scraped Google results, guessed personal emails and SMTP probing all break Ocean Air's rules |

## If you'd rather not use Google Places

* **At your volume it costs nothing, but it needs a card.** Each search is one *Text Search Enterprise* request: the first 1,000 a month are free, and the app stops at 900 (`DISCOVERY_PLACES_MONTHLY_LIMIT`). Google still requires a billing account before the key works.
* **Free and already in the app:** OpenStreetMap, and CSV import. For B2B travel the best free leads are usually **exhibitor lists of travel trade fairs** (for example FITUR in Madrid, BIT in Milan, TTG Travel Experience in Rimini, Arabian Travel Market in Dubai) and **member lists of travel-agency associations**: every company on them sells travel. Copy the list into a CSV with the columns `name`, `website`, `country_iso2`, `language` (and optionally `company_type`, `city`, `phone`) and run `import-leads file.csv --label "FITUR 2027"`, then research as usual.
* **Free, not built yet: Overture Maps Places.** An open dataset of more than 64 million places with websites and phones, no key, under permissive licences (CDLA Permissive 2.0, Apache 2.0 or CC0 depending on the record's source). It is downloaded as GeoParquet and queried by area (for example with DuckDB), so it would become a fifth source like OpenStreetMap. Foursquare's open places data now needs a free account and token; Overture already includes part of it.
