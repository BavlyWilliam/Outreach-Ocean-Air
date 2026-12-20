"""Gemini Live models behind the app's model interfaces. TEST ONLY (2026-12-20).

The app talks to Gemini with one request per answer (app/llm.py, app/discovery.py).
Live models only answer inside a streaming session (WebSocket), so these adapters open
one short session per question and hand back exactly what the app's own code expects:

  * LiveGrounded(model)  -> app.discovery GroundedModel: (text, usage, grounding)
                            Google Search is switched on in the session.
  * LiveJSON(model)      -> app.llm.JSONModel: (text, usage), for website research.

Nothing in the app imports this file. scripts/live_leads_trial.py uses it to compare
Live models with the normal ones on real searches, in a throwaway database. Needs
Google's SDK in the venv:  pip install google-genai
"""
from __future__ import annotations

import asyncio
import os

TIMEOUT = 120          # seconds for one complete answer
_client = None


def client():
    """One SDK client for the run, from GEMINI_API_KEY (.env is loaded by the caller)."""
    global _client
    if _client is None:
        try:
            from google import genai
        except ImportError:
            raise SystemExit("Install Google's SDK first:  pip install google-genai") from None
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if not key:
            raise SystemExit("GEMINI_API_KEY is not set in .env")
        _client = genai.Client(api_key=key)
    return _client


# Google's Live model IDs (ai.google.dev/gemini-api/docs/models, read 2026-12-20). There is no
# "Gemini 4 Live" ID. A key's model list does not always show Live models (on the 2026-12-20
# laptop run it showed none), so these are tried by name, best first.
KNOWN_LIVE = ("gemini-3.8-live", "gemini-3.8-live-extended-thinking", "gemini-3.1-flash-live-preview",
              "gemini-2.5-flash-native-audio-preview-12-2025")
NOT_GENERAL = ("transcrib", "translate", "tts")      # speech-only variants: no use for search
PROBE_TIMEOUT = 45


def listed_models() -> list[dict]:
    """Every model this key's model list shows, with the methods it supports (for the report)."""
    return [{"name": m.name.removeprefix("models/"), "actions": list(getattr(m, "supported_actions", None) or [])}
            for m in client().models.list()]


def live_models() -> list[str]:
    """Models the key's list marks as able to open a Live session (bidiGenerateContent)."""
    return sorted(m["name"] for m in listed_models() if "bidiGenerateContent" in m["actions"])


def candidates(wanted: str | None = None) -> list[str]:
    """The model named, else Google's Live IDs plus any other Live model the key lists."""
    if wanted:
        return [wanted]
    names = dict.fromkeys([*KNOWN_LIVE, *live_models()])
    return [n for n in names if not any(w in n.lower() for w in NOT_GENERAL)]


def probe(model: str) -> str | None:
    """None if `model` answers a one-line question in a Live session on this key, else
    Google's reason, in full. Costs one short session."""
    try:
        ask(model, "Answer in one word.", "Reply with the word OK.", search=False, timeout=PROBE_TIMEOUT)
        return None
    except RuntimeError as e:
        return str(e)


def pick_live_model(wanted: str | None = None, tried: dict | None = None) -> str:
    """The first candidate that answers. `tried` collects {model: Google's reason} for each
    one that did not; raises RuntimeError naming them all when none answers."""
    tried = {} if tried is None else tried
    for name in candidates(wanted):
        reason = probe(name)
        if reason is None:
            return name
        tried[name] = reason
    raise RuntimeError("No Live model answered on this key:\n" +
                       "\n".join(f"  {n}: {r}" for n, r in tried.items()))


async def _session(model: str, system: str, prompt: str, *, search: bool, modality: str) -> dict:
    from google.genai import types
    config = types.LiveConnectConfig(
        response_modalities=[modality],
        system_instruction=system,
        tools=[types.Tool(google_search=types.GoogleSearch())] if search else None,
        output_audio_transcription=types.AudioTranscriptionConfig() if modality == "AUDIO" else None,
    )
    out = {"text": [], "queries": [], "sources": [], "entry": None, "usage": {}}
    async with client().aio.live.connect(model=model, config=config) as session:
        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=prompt)]), turn_complete=True)
        async for msg in session.receive():
            u = msg.usage_metadata
            if u and u.total_token_count:
                out["usage"] = {"promptTokenCount": u.prompt_token_count,
                                "candidatesTokenCount": u.response_token_count,
                                "totalTokenCount": u.total_token_count}
            sc = msg.server_content
            if not sc:
                continue
            if sc.model_turn:
                out["text"] += [p.text for p in (sc.model_turn.parts or []) if p.text]
            if sc.output_transcription and sc.output_transcription.text:
                out["text"].append(sc.output_transcription.text)
            g = sc.grounding_metadata
            if g:
                out["queries"] += list(g.web_search_queries or [])
                out["sources"] += [c.web.uri for c in (g.grounding_chunks or []) if c.web and c.web.uri]
                if g.search_entry_point and g.search_entry_point.rendered_content:
                    out["entry"] = g.search_entry_point.rendered_content
            if sc.turn_complete:
                break
    out["text"] = "".join(out["text"])
    out["modality"] = modality
    return out


def ask(model: str, system: str, prompt: str, *, search: bool, timeout: int = TIMEOUT) -> dict:
    """One question, one Live session. Text answers first; a model that only speaks gets
    asked again for audio with a transcript. Raises RuntimeError with Google's reason."""
    last = None
    for modality in ("TEXT", "AUDIO"):
        try:
            return asyncio.run(asyncio.wait_for(
                _session(model, system, prompt, search=search, modality=modality), timeout))
        except asyncio.TimeoutError:
            raise RuntimeError(f"{model}: no complete answer within {timeout} s") from None
        except Exception as e:  # noqa: BLE001 - quota, modality, unknown model
            last = f"{model} ({modality}): {type(e).__name__}: {e}"[:1500]
            if modality == "TEXT" and any(w in str(e).lower() for w in ("modalit", "not supported", "audio")):
                continue
            break
    raise RuntimeError(last)


class LiveGrounded:
    """app.discovery GroundedModel over a Live session with Google Search."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.answers: list[dict] = []          # kept for the trial report

    def __call__(self, system: str, prompt: str):
        from app.discovery import DiscoveryError
        try:
            got = ask(self.model, system, prompt, search=True)
        except RuntimeError as e:
            raise DiscoveryError(f"Gemini Live search: {e}") from None
        self.answers.append(got)
        grounding = {"webSearchQueries": got["queries"],
                     "groundingChunks": [{"web": {"uri": u}} for u in got["sources"]]}
        if got["entry"]:
            grounding["searchEntryPoint"] = {"renderedContent": got["entry"]}
        return got["text"], got["usage"], grounding


class LiveJSON:
    """app.llm.JSONModel over a Live session (no Google Search): website research."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.calls = 0

    def __call__(self, system: str, prompt: str):
        from app.llm import LLMError
        self.calls += 1
        try:
            got = ask(self.model, system, prompt, search=False)
        except RuntimeError as e:
            raise LLMError(f"Gemini Live: {e}") from None
        return got["text"], got["usage"]
