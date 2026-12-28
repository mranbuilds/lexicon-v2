#!/usr/bin/env python3
"""Lexicon v2 local Mac backend.

Pure Python 3 standard library implementation:
- Calls Gemini API directly for vocabulary/paragraph analysis
- Calls local Kokoro TTS directly on localhost (no ngrok)
- Posts finished header-keyed entries to a thin secured Google Apps Script writer
- Embeds local Kokoro WAV audio directly into Anki via AnkiConnect

All `capture` and `anki` CLI outputs are strict JSON on stdout so macOS Shortcuts
can parse them reliably.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import datetime
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ENV_PATH = SCRIPT_DIR / ".env"

DEFAULT_CONFIG: Dict[str, str] = {
    "GEMINI_API_KEY": "",
    "GEMINI_MODEL": "gemini-2.5-flash",
    "APPS_SCRIPT_URL": "",
    "APPS_SCRIPT_SECRET": "",
    "KOKORO_URL": "http://127.0.0.1:8880/tts",
    "KOKORO_VOICE": "af_heart",
    "KOKORO_SPEED": "1.0",
    "KOKORO_TIMEOUT_SECONDS": "12",
    "TTS_ENGINE": "auto",
    "MACOS_SAY_VOICE": "Samantha",
    "AUDIO_DIR": "~/LexiconAudio",
    "ANKI_CONNECT_URL": "http://127.0.0.1:8765",
    "ANKI_DECK": "Default",
    "ANKI_MODEL": "Basic",
    "ANKI_FRONT_FIELD": "Front",
    "ANKI_BACK_FIELD": "Back",
    "ANKI_AUDIO_FIELD": "",
    "ANKI_TAGS": "lexicon",
    "ANKI_FIELD_MAP_JSON": "",
}


def load_env(env_path: Optional[Path] = None) -> Dict[str, str]:
    """Load key=value pairs from .env without overriding existing os.environ."""
    path = env_path or DEFAULT_ENV_PATH
    file_vars: Dict[str, str] = {}

    if path.is_file():
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            file_vars[key] = val

    config = dict(DEFAULT_CONFIG)
    for k, v in file_vars.items():
        config[k] = v
    for k in list(config.keys()):
        if k in os.environ:
            config[k] = os.environ[k]
    return config


def clean_text(text: Optional[str]) -> str:
    """Normalize OCR / selected text by collapsing internal whitespace/newlines."""
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", str(text)).strip()
    return cleaned


def sanitize_filename(word: str) -> str:
    """Create a filesystem-safe lowercase stem from a word or phrase."""
    stem = re.sub(r"[^a-zA-Z0-9]+", "_", word).strip("_").lower()
    return (stem or "lexicon")[:60]


def _http_json(
    url: str,
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
) -> Tuple[int, str]:
    """Execute an HTTP GET/POST request and return (status_code, response_text).

    Note on Google Apps Script:
    `script.google.com/macros/s/.../exec` responds to POST with HTTP 302 pointing
    to `script.googleusercontent.com/...`. Python's `urllib.request.HTTPRedirectHandler`
    follows 302 by switching POST -> GET on the redirect target, which is the
    exact behavior Apps Script expects to deliver the JSON output.
    """
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)

    data: Optional[bytes] = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
        method = "POST"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.getcode(), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body


def build_gemini_prompt(text: str, notes: str) -> str:
    return (
        f'Analyze the following text: "{text}".\n'
        f'Additional user notes: "{notes or "None"}".\n'
        "If it is a single word or short phrase, provide a JSON object with:\n"
        '- type: "word"\n'
        "- category: Autoselect a single broad academic/general category tag.\n"
        "- pronunciation: IPA spelling.\n"
        "- literalDefinition: Context-aware literal dictionary definition in English.\n"
        '- figurativeDefinition: Figurative or idiomatic definition (if none, write "None").\n'
        "- academicContext: Brief sentence on academic writing appropriateness.\n"
        "- partOfSpeech: The part of speech.\n"
        "- synonyms: Array of 2-3 synonyms in English.\n"
        "- example: An example sentence.\n"
        "- etymology: Brief etymology.\n"
        "- translation: Accurate Persian (Farsi) translation.\n"
        "If it is a sentence or paragraph, provide a JSON object with:\n"
        '- type: "paragraph"\n'
        "- category: Autoselect a single broad category tag.\n"
        "- translation: Accurate Persian (Farsi) translation.\n"
    )


def call_gemini(text: str, notes: str, config: Dict[str, str]) -> Dict[str, Any]:
    api_key = config.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing GEMINI_API_KEY in .env")

    model = config.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": build_gemini_prompt(text, notes)}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    status, body = _http_json(
        url,
        payload=payload,
        headers={"x-goog-api-key": api_key},
        timeout=30.0,
    )
    if status != 200:
        raise RuntimeError(f"Gemini API error (HTTP {status}): {body[:400]}")

    parsed = json.loads(body)
    candidates = parsed.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates: {body[:300]}")
    parts = candidates[0].get("content", {}).get("parts", [])
    raw_text = "".join(p.get("text", "") for p in parts).strip()
    if not raw_text:
        raise RuntimeError("Gemini returned empty response text")
    return json.loads(raw_text)


def call_kokoro(
    word: str,
    config: Dict[str, str],
    now_ms: Optional[int] = None,
    timeout_override: Optional[float] = None,
) -> Dict[str, Any]:
    """Call local Kokoro TTS server and save WAV to AUDIO_DIR. Never raises."""
    url = config.get("KOKORO_URL", "").strip()
    if not url:
        return {
            "audioFile": "",
            "audioPath": "",
            "audioAvailable": False,
            "audioSource": "",
            "audioError": "KOKORO_URL is not configured",
        }

    voice = config.get("KOKORO_VOICE", "af_heart").strip() or "af_heart"
    try:
        speed = float(config.get("KOKORO_SPEED", "1.0"))
    except ValueError:
        speed = 1.0
    if timeout_override is not None:
        timeout = timeout_override
    else:
        try:
            timeout = float(config.get("KOKORO_TIMEOUT_SECONDS", "12"))
        except ValueError:
            timeout = 12.0

    try:
        status, body = _http_json(
            url,
            payload={"text": word, "voice": voice, "speed": speed},
            timeout=timeout,
        )
        if status != 200:
            return {
                "audioFile": "",
                "audioPath": "",
                "audioAvailable": False,
                "audioSource": "",
                "audioError": f"Kokoro HTTP {status}: {body[:200]}",
            }
        data = json.loads(body)
        audio_b64 = data.get("audio_b64")
        if not audio_b64:
            return {
                "audioFile": "",
                "audioPath": "",
                "audioAvailable": False,
                "audioSource": "",
                "audioError": "Kokoro response missing audio_b64",
            }

        audio_bytes = base64.b64decode(audio_b64)
        ts = now_ms if now_ms is not None else int(time.time() * 1000)
        filename = f"{sanitize_filename(word)}_{ts}.wav"
        audio_dir = Path(os.path.expanduser(config.get("AUDIO_DIR", "~/LexiconAudio")))
        audio_dir.mkdir(parents=True, exist_ok=True)
        audio_path = audio_dir / filename
        audio_path.write_bytes(audio_bytes)
        return {
            "audioFile": filename,
            "audioPath": str(audio_path),
            "audioAvailable": True,
            "audioSource": "kokoro",
            "audioError": "",
        }
    except Exception as exc:  # noqa: BLE001 - graceful degradation for local TTS
        return {
            "audioFile": "",
            "audioPath": "",
            "audioAvailable": False,
            "audioSource": "",
            "audioError": str(exc),
        }


def call_macos_say(word: str, config: Dict[str, str], now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Generate a local WAV file using built-in macOS `say` + `afconvert`. Never raises."""
    ts = now_ms if now_ms is not None else int(time.time() * 1000)
    filename = f"{sanitize_filename(word)}_{ts}.wav"
    audio_dir = Path(os.path.expanduser(config.get("AUDIO_DIR", "~/LexiconAudio")))
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_path = audio_dir / filename
    voice = config.get("MACOS_SAY_VOICE", "Samantha").strip()

    tmp_aiff: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".aiff", delete=False) as tmp:
            tmp_aiff = Path(tmp.name)

        say_cmd = ["/usr/bin/say"]
        if voice:
            say_cmd.extend(["-v", voice])
        say_cmd.extend(["-o", str(tmp_aiff), "--", word])
        proc = subprocess.run(say_cmd, capture_output=True, text=True, check=False, timeout=15)

        if proc.returncode != 0 and voice:
            proc = subprocess.run(
                ["/usr/bin/say", "-o", str(tmp_aiff), "--", word],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
        if proc.returncode != 0:
            return {
                "audioFile": "",
                "audioPath": "",
                "audioAvailable": False,
                "audioSource": "",
                "audioError": f"macOS say failed: {proc.stderr.strip() or proc.returncode}",
            }

        conv = subprocess.run(
            ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16", str(tmp_aiff), str(audio_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if conv.returncode != 0 or not audio_path.is_file():
            return {
                "audioFile": "",
                "audioPath": "",
                "audioAvailable": False,
                "audioSource": "",
                "audioError": f"afconvert failed: {conv.stderr.strip() or conv.returncode}",
            }

        return {
            "audioFile": filename,
            "audioPath": str(audio_path),
            "audioAvailable": True,
            "audioSource": "macos",
            "audioError": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "audioFile": "",
            "audioPath": "",
            "audioAvailable": False,
            "audioSource": "",
            "audioError": str(exc),
        }
    finally:
        if tmp_aiff is not None:
            try:
                tmp_aiff.unlink(missing_ok=True)
            except OSError:
                pass


def generate_audio(word: str, config: Dict[str, str], now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Generate pronunciation audio according to TTS_ENGINE (auto | kokoro | macos)."""
    engine = (config.get("TTS_ENGINE", "auto") or "auto").strip().lower()
    if engine == "macos":
        return call_macos_say(word, config, now_ms=now_ms)
    if engine == "kokoro":
        return call_kokoro(word, config, now_ms=now_ms)

    # auto: try local Kokoro quickly first, then fall back to built-in macOS `say`
    try:
        cfg_timeout = float(config.get("KOKORO_TIMEOUT_SECONDS", "12"))
    except ValueError:
        cfg_timeout = 12.0
    kokoro_res = call_kokoro(word, config, now_ms=now_ms, timeout_override=min(cfg_timeout, 2.5))
    if kokoro_res.get("audioAvailable"):
        return kokoro_res
    return call_macos_say(word, config, now_ms=now_ms)


def post_to_sheet(entry: Dict[str, Any], config: Dict[str, str]) -> Dict[str, Any]:
    """Post a finished, header-keyed lexicon entry to the thin secured Apps Script writer."""
    url = config.get("APPS_SCRIPT_URL", "").strip()
    secret = config.get("APPS_SCRIPT_SECRET", "").strip()
    if not url:
        return {"sheetStatus": "skipped", "sheetError": "APPS_SCRIPT_URL is not configured"}
    if not secret:
        return {"sheetStatus": "error", "sheetError": "APPS_SCRIPT_SECRET is not configured"}

    try:
        status, body = _http_json(
            url,
            payload={"secret": secret, "entry": entry},
            timeout=25.0,
        )
        if status != 200:
            return {"sheetStatus": "error", "sheetError": f"Apps Script HTTP {status}: {body[:250]}"}
        resp = json.loads(body)
        if resp.get("status") != "Success":
            return {"sheetStatus": "error", "sheetError": resp.get("message", body[:250])}
        return {"sheetStatus": "ok", "sheetError": ""}
    except Exception as exc:  # noqa: BLE001
        return {"sheetStatus": "error", "sheetError": str(exc)}


def format_synonyms(raw_syns: Any) -> str:
    if isinstance(raw_syns, list):
        return ", ".join(str(s).strip() for s in raw_syns if str(s).strip())
    return str(raw_syns or "").strip()


def run_capture(
    text: str,
    notes: str = "",
    source: str = "Unknown Source",
    request_type: str = "vocabulary",
    config: Optional[Dict[str, str]] = None,
    skip_sheet: bool = False,
    skip_audio: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    cfg = config if config is not None else load_env()
    cleaned_word = clean_text(text)
    if not cleaned_word:
        return {"status": "Error", "message": "No text received."}

    cleaned_notes = str(notes or "").strip()
    cleaned_source = clean_text(source) or "Unknown Source"
    now_dt = datetime.datetime.now()
    timestamp_str = now_dt.strftime("%m/%d/%Y %H:%M:%S")
    now_ms = int(now_dt.timestamp() * 1000)

    if dry_run:
        return {
            "status": "Success",
            "dryRun": True,
            "type": "word",
            "word": cleaned_word,
            "translation": "(dry-run)",
            "ipa": "",
            "partOfSpeech": "",
            "definition": "(dry-run: no external calls made)",
            "figurativeDefinition": "None",
            "academicContext": "",
            "synonyms": "",
            "example": "",
            "etymology": "",
            "category": "DryRun",
            "source": cleaned_source,
            "notes": cleaned_notes,
            "audioFile": "",
            "audioPath": "",
            "audioAvailable": False,
            "audioError": "skipped (dry-run)",
            "sheetStatus": "skipped",
            "sheetError": "",
            "timestamp": timestamp_str,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        gemini_future = pool.submit(call_gemini, cleaned_word, cleaned_notes, cfg)
        if skip_audio:
            kokoro_result = {
                "audioFile": "",
                "audioPath": "",
                "audioAvailable": False,
                "audioSource": "",
                "audioError": "skipped",
            }
            ai_data = gemini_future.result()
        else:
            kokoro_future = pool.submit(generate_audio, cleaned_word, cfg, now_ms)
            ai_data = gemini_future.result()
            kokoro_result = kokoro_future.result()

    entry_type = ai_data.get("type") or "word"
    synonyms_str = format_synonyms(ai_data.get("synonyms"))
    pronunciation_url = (
        f"local:{kokoro_result['audioFile']}"
        if kokoro_result["audioAvailable"]
        else "unavailable"
    )

    if entry_type == "word":
        sheet_entry = {
            "timestamp": timestamp_str,
            "category": ai_data.get("category") or "General",
            "word": cleaned_word,
            "translation": ai_data.get("translation") or "",
            "ipa": ai_data.get("pronunciation") or "",
            "partOfSpeech": ai_data.get("partOfSpeech") or "",
            "literalDefinition": ai_data.get("literalDefinition") or "",
            "figurativeDefinition": ai_data.get("figurativeDefinition") or "",
            "academicContext": ai_data.get("academicContext") or "",
            "synonyms": synonyms_str,
            "example": ai_data.get("example") or "",
            "etymology": ai_data.get("etymology") or "",
            "source": cleaned_source,
            "notes": cleaned_notes,
            "pronunciationUrl": pronunciation_url,
        }
    else:
        sheet_entry = {
            "timestamp": timestamp_str,
            "category": ai_data.get("category") or "General",
            "word": cleaned_word,
            "translation": ai_data.get("translation") or "",
            "ipa": "",
            "partOfSpeech": "Paragraph",
            "literalDefinition": "",
            "figurativeDefinition": "",
            "academicContext": "",
            "synonyms": "",
            "example": "",
            "etymology": "",
            "source": cleaned_source,
            "notes": cleaned_notes,
            "pronunciationUrl": "",
        }

    if skip_sheet or request_type == "prosody":
        sheet_result = {"sheetStatus": "skipped", "sheetError": ""}
    else:
        sheet_result = post_to_sheet(sheet_entry, cfg)

    return {
        "status": "Success",
        "type": entry_type,
        "word": cleaned_word,
        "translation": sheet_entry["translation"],
        "ipa": sheet_entry["ipa"],
        "partOfSpeech": sheet_entry["partOfSpeech"],
        "definition": sheet_entry["literalDefinition"] or "No definition found.",
        "figurativeDefinition": sheet_entry["figurativeDefinition"],
        "academicContext": sheet_entry["academicContext"],
        "synonyms": sheet_entry["synonyms"],
        "example": sheet_entry["example"],
        "etymology": sheet_entry["etymology"],
        "category": sheet_entry["category"],
        "source": cleaned_source,
        "notes": cleaned_notes,
        "audioFile": kokoro_result["audioFile"],
        "audioPath": kokoro_result["audioPath"],
        "audioAvailable": kokoro_result["audioAvailable"],
        "audioSource": kokoro_result.get("audioSource", ""),
        "audioError": kokoro_result["audioError"],
        "sheetStatus": sheet_result["sheetStatus"],
        "sheetError": sheet_result["sheetError"],
        "timestamp": timestamp_str,
    }


def _anki_invoke(action: str, params: Optional[Dict[str, Any]], config: Dict[str, str]) -> Any:
    url = config.get("ANKI_CONNECT_URL", "http://127.0.0.1:8765").strip()
    payload: Dict[str, Any] = {"action": action, "version": 6}
    if params is not None:
        payload["params"] = params
    try:
        status, body = _http_json(url, payload=payload, timeout=10.0)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"Could not reach AnkiConnect at {url}. Is Anki desktop running? ({exc})"
        ) from exc

    if status != 200:
        raise RuntimeError(f"AnkiConnect HTTP {status}: {body[:250]}")
    resp = json.loads(body)
    if resp.get("error"):
        raise RuntimeError(f"AnkiConnect error ({action}): {resp['error']}")
    return resp.get("result")


class _SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return ""


def build_anki_fields(capture_data: Dict[str, Any], config: Dict[str, str]) -> Dict[str, str]:
    word = str(capture_data.get("word") or "").strip()
    ipa = str(capture_data.get("ipa") or "").strip()
    translation = str(capture_data.get("translation") or "").strip()
    pos = str(capture_data.get("partOfSpeech") or "").strip()
    definition = str(capture_data.get("definition") or "").strip()
    figurative = str(capture_data.get("figurativeDefinition") or "").strip()
    academic = str(capture_data.get("academicContext") or "").strip()
    synonyms = str(capture_data.get("synonyms") or "").strip()
    example = str(capture_data.get("example") or "").strip()
    etymology = str(capture_data.get("etymology") or "").strip()
    category = str(capture_data.get("category") or "").strip()
    source = str(capture_data.get("source") or "").strip()
    notes = str(capture_data.get("notes") or "").strip()
    audio_file = str(capture_data.get("audioFile") or "").strip()
    audio_tag = f"[sound:{audio_file}]" if audio_file else ""

    custom_map_raw = config.get("ANKI_FIELD_MAP_JSON", "").strip()
    if custom_map_raw:
        template_map = json.loads(custom_map_raw)
        ctx = _SafeFormatDict(
            word=word,
            ipa=ipa,
            translation=translation,
            partOfSpeech=pos,
            definition=definition,
            figurativeDefinition=figurative,
            academicContext=academic,
            synonyms=synonyms,
            example=example,
            etymology=etymology,
            category=category,
            source=source,
            notes=notes,
            audioTag=audio_tag,
        )
        return {field: str(tmpl).format_map(ctx) for field, tmpl in template_map.items()}

    front_field = config.get("ANKI_FRONT_FIELD", "Front").strip() or "Front"
    back_field = config.get("ANKI_BACK_FIELD", "Back").strip() or "Back"
    audio_field = config.get("ANKI_AUDIO_FIELD", "").strip()

    front_parts = [f"<b>{html.escape(word)}</b>"]
    if ipa:
        front_parts.append(f"<div style='color:#666;font-size:0.9em;'>{html.escape(ipa)}</div>")
    front_html = "".join(front_parts)

    back_lines: List[str] = []
    if translation:
        back_lines.append(f"<div dir='rtl' style='font-size:1.1em;'><b>{html.escape(translation)}</b></div>")
    if pos:
        back_lines.append(f"<i>{html.escape(pos)}</i>")
    if definition:
        back_lines.append(f"<div>{html.escape(definition)}</div>")
    if figurative and figurative.lower() != "none":
        back_lines.append(f"<div><b>Figurative:</b> {html.escape(figurative)}</div>")
    if example:
        back_lines.append(f"<div style='margin-top:6px;'><i>{html.escape(example)}</i></div>")
    if notes:
        back_lines.append(f"<div style='margin-top:6px;color:#555;'><b>Note:</b> {html.escape(notes)}</div>")

    fields: Dict[str, str] = {front_field: front_html}
    if audio_field:
        fields[back_field] = "<br>".join(back_lines)
        fields[audio_field] = audio_tag
    else:
        if audio_tag:
            back_lines.append(audio_tag)
        fields[back_field] = "<br>".join(back_lines)

    return fields


def send_to_anki(capture_data: Dict[str, Any], config: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    cfg = config if config is not None else load_env()
    word = str(capture_data.get("word") or "").strip()
    if not word:
        return {"status": "Error", "message": "Missing word in capture payload."}

    audio_stored = False
    audio_path_str = str(capture_data.get("audioPath") or "").strip()
    audio_file = str(capture_data.get("audioFile") or "").strip()
    if audio_path_str and audio_file:
        audio_path = Path(os.path.expanduser(audio_path_str))
        if audio_path.is_file():
            audio_b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")
            _anki_invoke(
                "storeMediaFile",
                {"filename": audio_file, "data": audio_b64},
                cfg,
            )
            audio_stored = True

    deck = cfg.get("ANKI_DECK", "Default").strip() or "Default"
    model = cfg.get("ANKI_MODEL", "Basic").strip() or "Basic"
    tags = [t.strip() for t in cfg.get("ANKI_TAGS", "lexicon").split(",") if t.strip()]
    fields = build_anki_fields(capture_data, cfg)

    note_id = _anki_invoke(
        "addNote",
        {
            "note": {
                "deckName": deck,
                "modelName": model,
                "fields": fields,
                "options": {"allowDuplicate": False},
                "tags": tags,
            }
        },
        cfg,
    )
    return {
        "status": "Success",
        "noteId": note_id,
        "deck": deck,
        "model": model,
        "audioStored": audio_stored,
        "audioFile": audio_file if audio_stored else "",
    }


def inspect_anki(config: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    cfg = config if config is not None else load_env()
    decks = _anki_invoke("deckNames", None, cfg)
    models = _anki_invoke("modelNames", None, cfg)
    model_fields: Dict[str, List[str]] = {}
    for m in models:
        model_fields[m] = _anki_invoke("modelFieldNames", {"modelName": m}, cfg)
    return {"status": "Success", "decks": decks, "models": model_fields}


def run_health(config: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    cfg = config if config is not None else load_env()
    checks: Dict[str, Any] = {
        "envFileExists": DEFAULT_ENV_PATH.is_file(),
        "envFilePath": str(DEFAULT_ENV_PATH),
        "geminiKeySet": bool(cfg.get("GEMINI_API_KEY", "").strip()),
        "geminiModel": cfg.get("GEMINI_MODEL", "gemini-2.5-flash"),
        "appsScriptConfigured": bool(
            cfg.get("APPS_SCRIPT_URL", "").strip() and cfg.get("APPS_SCRIPT_SECRET", "").strip()
        ),
        "audioDir": str(Path(os.path.expanduser(cfg.get("AUDIO_DIR", "~/LexiconAudio")))),
    }

    # Check Kokoro reachability (connect to base origin or /tts)
    kokoro_url = cfg.get("KOKORO_URL", "").strip()
    if kokoro_url:
        parsed = urllib.parse.urlparse(kokoro_url)
        probe_url = f"{parsed.scheme}://{parsed.netloc}/"
        try:
            code, _ = _http_json(probe_url, timeout=3.0)
            checks["kokoroReachable"] = True
            checks["kokoroProbeStatus"] = code
        except Exception as exc:  # noqa: BLE001
            checks["kokoroReachable"] = False
            checks["kokoroError"] = str(exc)
    else:
        checks["kokoroReachable"] = False
        checks["kokoroError"] = "KOKORO_URL not set"

    # Check AnkiConnect reachability
    try:
        version = _anki_invoke("version", None, cfg)
        checks["ankiConnectReachable"] = True
        checks["ankiConnectVersion"] = version
    except Exception as exc:  # noqa: BLE001
        checks["ankiConnectReachable"] = False
        checks["ankiConnectError"] = str(exc)

    return {"status": "Success", "checks": checks}


def run_backfill_audio(words: List[str], config: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    cfg = config if config is not None else load_env()
    results: List[Dict[str, Any]] = []
    for raw_word in words:
        word = clean_text(raw_word)
        if not word:
            continue
        res = call_kokoro(word, cfg)
        results.append({"word": word, **res})
    return {"status": "Success", "results": results}


def _read_stdin_json() -> Dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("Expected JSON on stdin, got empty input.")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object on stdin.")
    return parsed


def _emit(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _osascript(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["osascript", "-e", script, "--", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _mac_prompt_text(prompt: str, title: str, default_answer: str = "") -> Optional[str]:
    """Show a native macOS text input dialog. Returns None if cancelled."""
    script = (
        "on run argv\n"
        "  set msg to item 1 of argv\n"
        "  set ttl to item 2 of argv\n"
        "  set defAns to item 3 of argv\n"
        '  set res to display dialog msg default answer defAns with title ttl buttons {"Cancel", "Save"} default button "Save"\n'
        "  return text returned of res\n"
        "end run"
    )
    proc = _osascript(script, prompt, title, default_answer)
    if proc.returncode != 0:
        return None
    return proc.stdout.rstrip("\r\n")


def _mac_choose_button(
    message: str,
    title: str,
    buttons: List[str],
    default_button: str,
) -> Optional[str]:
    """Show a native macOS dialog with custom buttons. Returns clicked button name or None."""
    btn_list = ", ".join(json.dumps(b) for b in buttons)
    script = (
        "on run argv\n"
        "  set msg to item 1 of argv\n"
        "  set ttl to item 2 of argv\n"
        "  set defBtn to item 3 of argv\n"
        f"  set res to display dialog msg with title ttl buttons {{{btn_list}}} default button defBtn\n"
        "  return button returned of res\n"
        "end run"
    )
    proc = _osascript(script, message, title, default_button)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _mac_alert(title: str, message: str) -> None:
    script = (
        "on run argv\n"
        "  display alert (item 1 of argv) message (item 2 of argv) as warning\n"
        "end run"
    )
    _osascript(script, title, message)


def _mac_notify(title: str, message: str) -> None:
    script = (
        "on run argv\n"
        "  display notification (item 2 of argv) with title (item 1 of argv)\n"
        "end run"
    )
    _osascript(script, title, message)


def _is_anki_running(config: Dict[str, str]) -> bool:
    """Fast 0.5s probe to check whether AnkiConnect is currently reachable."""
    url = config.get("ANKI_CONNECT_URL", "http://127.0.0.1:8765").strip()
    if not url:
        return False
    try:
        status, _ = _http_json(url, payload={"action": "version", "version": 6}, timeout=0.5)
        return status == 200
    except Exception:  # noqa: BLE001
        return False


def _play_audio(audio_path: str) -> None:
    if audio_path and Path(audio_path).is_file():
        subprocess.run(["/usr/bin/afplay", audio_path], check=False, timeout=20)


def run_interactive(
    text: str,
    source: str = "Unknown Source",
    config: Optional[Dict[str, str]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Native macOS dialog workflow so the Shortcut only needs 4 actions."""
    cfg = config if config is not None else load_env()
    cleaned_word = clean_text(text)
    if not cleaned_word:
        return {"status": "Cancelled", "message": "Empty text"}

    notes = _mac_prompt_text(
        f'Notes for "{cleaned_word}"? (Leave blank if none)',
        "Lexicon v2",
        "",
    )
    if notes is None:
        return {"status": "Cancelled", "message": "User cancelled"}

    result = run_capture(
        text=cleaned_word,
        notes=notes,
        source=source,
        config=cfg,
        dry_run=dry_run,
    )
    if result.get("status") != "Success":
        _mac_alert("Lexicon Error", str(result.get("message") or "Unknown error"))
        return result

    word = result.get("word") or cleaned_word
    ipa = result.get("ipa") or ""
    translation = result.get("translation") or ""
    definition = result.get("definition") or ""
    sheet_status = result.get("sheetStatus") or "skipped"
    audio_ok = bool(result.get("audioAvailable"))
    audio_source = result.get("audioSource") or ""
    audio_path = result.get("audioPath") or ""

    lines: List[str] = [f"{word}  {ipa}".strip()]
    if translation:
        lines.append(translation)
    if definition:
        lines.append("")
        lines.append(definition)

    sheet_label = (
        "OK"
        if sheet_status == "ok"
        else ("Skipped" if sheet_status == "skipped" else f"Error ({result.get('sheetError')})")
    )
    if audio_ok:
        src_name = "Kokoro" if audio_source == "kokoro" else "macOS"
        audio_label = f"Ready ({src_name})"
    else:
        audio_label = "Unavailable"
    lines.append("")
    lines.append(f"Sheet: {sheet_label} | Audio: {audio_label}")
    dialog_body = "\n".join(lines)

    anki_running = _is_anki_running(cfg)
    if anki_running:
        buttons = ["Play Audio", "Skip Anki", "Send to Anki"] if audio_ok else ["Skip Anki", "Send to Anki"]
        default_btn = "Send to Anki"
    else:
        buttons = ["Play Audio", "Done"] if audio_ok else ["Done"]
        default_btn = "Done"

    while True:
        choice = _mac_choose_button(dialog_body, "Lexicon v2", buttons, default_btn)
        if choice == "Play Audio":
            _play_audio(audio_path)
            continue
        break

    if choice == "Send to Anki":
        try:
            anki_res = send_to_anki(result, config=cfg)
        except Exception as exc:  # noqa: BLE001
            anki_res = {"status": "Error", "message": str(exc)}
        if anki_res.get("status") == "Success":
            _mac_notify("Lexicon v2", f'Added "{word}" to Anki')
        else:
            _mac_alert("Anki Error", str(anki_res.get("message") or "Could not add to Anki"))
        result["anki"] = anki_res
    else:
        _mac_notify("Lexicon v2", f'Saved "{word}" to Lexicon')

    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lexicon.py",
        description="Lexicon v2 local Mac backend (Gemini + local Kokoro TTS + Sheets + AnkiConnect).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture", help="Analyze text, generate local audio, and log to Google Sheet.")
    cap.add_argument("--stdin-json", action="store_true", help="Read {text, notes, source, type} JSON from stdin.")
    cap.add_argument("--text", default="", help="Word, phrase, or paragraph to capture.")
    cap.add_argument("--notes", default="", help="Optional personal notes.")
    cap.add_argument("--source", default="Unknown Source", help="Source application / window.")
    cap.add_argument("--type", default="vocabulary", help="Request type (vocabulary or prosody).")
    cap.add_argument("--skip-sheet", action="store_true", help="Do not post to Google Apps Script.")
    cap.add_argument("--skip-audio", action="store_true", help="Skip local Kokoro TTS generation.")
    cap.add_argument("--dry-run", action="store_true", help="Validate & clean input without network calls.")

    anki = sub.add_parser("anki", help="Create an Anki flashcard with embedded audio from capture JSON.")
    anki.add_argument("--stdin-json", action="store_true", help="Read capture output JSON from stdin.")
    anki.add_argument("--file", default="", help="Path to a JSON file produced by `capture`.")

    sub.add_parser("anki-inspect", help="List available Anki decks, note types, and field names.")
    sub.add_parser("health", help="Check .env configuration and local Kokoro / AnkiConnect reachability.")

    bf = sub.add_parser("backfill-audio", help="Generate local Kokoro WAV files for a list of words.")
    bf.add_argument("words", nargs="+", help="Words or phrases to synthesize.")

    inter = sub.add_parser("interactive", help="Run full capture + Anki workflow with native macOS dialogs.")
    inter.add_argument("--source", default="Unknown Source", help="Source application / window.")
    inter.add_argument("--text", default="", help="Captured text (if omitted, reads from stdin).")
    inter.add_argument("--dry-run", action="store_true", help="Test dialogs without external API calls.")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_env()

    try:
        if args.command == "capture":
            if args.stdin_json:
                data = _read_stdin_json()
                text = data.get("text") or data.get("word") or ""
                notes = data.get("notes") or ""
                source = data.get("source") or "Unknown Source"
                req_type = data.get("type") or "vocabulary"
            else:
                text = args.text
                notes = args.notes
                source = args.source
                req_type = args.type

            result = run_capture(
                text=text,
                notes=notes,
                source=source,
                request_type=req_type,
                config=config,
                skip_sheet=args.skip_sheet,
                skip_audio=args.skip_audio,
                dry_run=args.dry_run,
            )
            _emit(result)
            return 0 if result.get("status") == "Success" else 1

        if args.command == "anki":
            if args.stdin_json:
                data = _read_stdin_json()
            elif args.file:
                data = json.loads(Path(args.file).read_text(encoding="utf-8"))
            else:
                raise ValueError("Pass --stdin-json or --file <path> to `anki`.")
            result = send_to_anki(data, config=config)
            _emit(result)
            return 0 if result.get("status") == "Success" else 1

        if args.command == "anki-inspect":
            _emit(inspect_anki(config=config))
            return 0

        if args.command == "health":
            _emit(run_health(config=config))
            return 0

        if args.command == "backfill-audio":
            _emit(run_backfill_audio(args.words, config=config))
            return 0

        if args.command == "interactive":
            text = args.text if args.text else sys.stdin.read()
            result = run_interactive(
                text=text,
                source=args.source,
                config=config,
                dry_run=args.dry_run,
            )
            return 0 if result.get("status") in ("Success", "Cancelled") else 1

        _emit({"status": "Error", "message": f"Unknown command: {args.command}"})
        return 1
    except Exception as exc:  # noqa: BLE001
        _emit({"status": "Error", "message": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
