"""One-off test (2026-12-20): can the Gemini Live models do the app's lead search?

The AI Studio rate-limit page shows "Unlimited" requests for Live models. Live models are
built for real-time voice and video sessions, not for the app's search requests, so this
script tries them the way the app would use them before any app code depends on them.

Run it from the project folder, with the venv active:

    pip install google-genai
    python scripts/live_search_check.py                  # tries Google's Live model IDs in turn
    python scripts/live_search_check.py MODEL [MODEL]    # tests only the models you name

For each model it opens one Live session with Google Search switched on, sends the app's
exact lead-search prompt (tour operators in Madrid, in Spanish), waits up to 90 seconds and
reports: an error, or how long it took, whether Google Search was used, and whether the app
could read the companies out of the answer. It sends no email and does not touch the
database. Each model tried uses one session of that model's quota.

The results are also saved to data/live_search_test.json (data/ is not committed):
paste that file's contents back to Claude.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from app.discovery import SEARCH_SYSTEM, TYPE_TERMS, SearchAnswer, _json_from_text, build_query  # noqa: E402

import live_gemini  # noqa: E402  (same folder: Google's Live model IDs, the key's model list)

TIMEOUT = 90          # seconds per model
LIMIT = 5             # companies asked for, as a small app search
COMPANY_TYPE, LOCATION, LANGUAGE = "tour_operator", "Madrid", "es"


def search_prompt() -> tuple[str, str]:
    """The same prompt app/discovery.py run_gemini_search sends."""
    query = build_query(COMPANY_TYPE, LOCATION, LANGUAGE)
    prompt = (f"Search Google for: {query}\nFind up to {LIMIT} {TYPE_TERMS['en'][COMPANY_TYPE]} "
              f"companies based in or serving {LOCATION} whose customers could buy trips or experiences "
              f"in the UAE, Egypt or Morocco. Search in the local language ({LANGUAGE}). "
              f"Return at most {LIMIT} companies.\n"
              f"JSON schema:\n{json.dumps(SearchAnswer.model_json_schema(), ensure_ascii=False)}")
    return query, prompt


async def one_session(client, types, model: str, modality: str, prompt: str) -> dict:
    config = types.LiveConnectConfig(
        response_modalities=[modality],
        system_instruction=SEARCH_SYSTEM,
        tools=[types.Tool(google_search=types.GoogleSearch())],
        output_audio_transcription=types.AudioTranscriptionConfig() if modality == "AUDIO" else None,
    )
    parts: list[str] = []
    queries: list[str] = []
    sources: list[str] = []
    tokens = None
    async with client.aio.live.connect(model=model, config=config) as session:
        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=prompt)]), turn_complete=True)
        async for msg in session.receive():
            if msg.usage_metadata and msg.usage_metadata.total_token_count:
                tokens = msg.usage_metadata.total_token_count
            sc = msg.server_content
            if not sc:
                continue
            if sc.model_turn:
                parts += [p.text for p in (sc.model_turn.parts or []) if p.text]
            if sc.output_transcription and sc.output_transcription.text:
                parts.append(sc.output_transcription.text)
            g = sc.grounding_metadata
            if g:
                queries += list(g.web_search_queries or [])
                sources += [c.web.uri for c in (g.grounding_chunks or []) if c.web and c.web.uri]
            if sc.turn_complete:
                break
    return {"text": "".join(parts), "search_queries": queries, "sources": sources[:10], "tokens": tokens}


def readable_companies(text: str) -> tuple[list[str], str | None]:
    """What the app would store: the company names, or why it could not read the answer."""
    try:
        answer = SearchAnswer.model_validate_json(_json_from_text(text))
        return [c.name for c in answer.companies], None
    except Exception as e:  # noqa: BLE001 - report any parse failure
        return [], str(e).splitlines()[0][:200]


async def test_model(client, types, model: str, prompt: str) -> dict:
    result: dict = {"model": model}
    for modality in ("TEXT", "AUDIO"):            # AUDIO + transcript when a model cannot answer in text
        started = time.monotonic()
        try:
            got = await asyncio.wait_for(one_session(client, types, model, modality, prompt), TIMEOUT)
        except asyncio.TimeoutError:
            result.update(modality=modality, ok=False, error=f"no complete answer within {TIMEOUT} s")
            return result
        except Exception as e:  # noqa: BLE001 - quota, unsupported modality, unknown model ...
            err = f"{type(e).__name__}: {e}"[:1500]
            result.update(modality=modality, ok=False, error=err)
            if modality == "TEXT" and any(w in err.lower() for w in ("modalit", "not supported", "audio")):
                continue                            # try once more with audio + transcript
            return result
        companies, parse_error = readable_companies(got["text"])
        result.update(
            modality=modality, ok=bool(companies), error=parse_error,
            seconds=round(time.monotonic() - started, 1), tokens=got["tokens"],
            used_google_search=bool(got["search_queries"]), search_queries=got["search_queries"],
            sources=got["sources"], companies_the_app_could_read=companies,
            answer_start=got["text"][:300])
        return result
    return result


async def main(names: list[str]) -> None:
    try:
        from google import genai  # noqa: F401  (checks the SDK is installed)
        from google.genai import types
    except ImportError:
        sys.exit("Install Google's SDK first:  pip install google-genai")
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        sys.exit("GEMINI_API_KEY is not set in .env")
    client = live_gemini.client()
    listed = live_gemini.listed_models()
    available = [m["name"] for m in listed if "bidiGenerateContent" in m["actions"]]
    print(f"Your key lists {len(listed)} models; marked as Live: {', '.join(available) or 'none'}")
    if not names:
        names = live_gemini.candidates()          # Google's Live IDs, tried even when not listed
    print(f"Trying: {', '.join(names)}")
    query, prompt = search_prompt()
    print(f"Search: {query}  (up to {LIMIT} companies, Google Search on, {TIMEOUT} s per model)\n")
    results = []
    for name in names:
        print(f"- {name} ...", flush=True)
        r = await test_model(client, types, name, prompt)
        results.append(r)
        if r.get("ok"):
            print(f"  OK in {r['seconds']} s ({r['modality']}): {len(r['companies_the_app_could_read'])} companies,"
                  f" Google Search used: {r['used_google_search']}")
        else:
            print(f"  NOT USABLE ({r.get('modality')}): {r.get('error')}")
    out = ROOT / "data" / "live_search_test.json"
    out.write_text(json.dumps({"query": query, "available_live_models": available, "results": results,
                               "models_the_key_lists": listed}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved: {out}  (paste its contents back to Claude)")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
