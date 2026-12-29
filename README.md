# Lexicon v2 (Local Mac Backend)

![Lexicon v2: select a word, add a note, then save it to a sheet and Anki](demo.gif)

*A drawing that shows how it works, not a screen recording.*

A local vocabulary capture pipeline:

```
macOS Shortcut v2
   │  (stdin JSON: text, notes, source)
   ▼
lexicon.py (pure Python 3 stdlib, zero pip deps)
   ├──► Language model API (word analysis, IPA, Persian translation)
   ├──► Local Kokoro TTS (http://127.0.0.1:<port>/tts -> ~/LexiconAudio/*.wav)
   ├──► Thin Secured Apps Script Writer -> Google Sheet (header-aware, newest-first)
   └──► AnkiConnect (127.0.0.1:8765) -> embeds local .wav + creates flashcard
```

## Quick Setup (5 minutes)

### 1. Create `.env`
```bash
cd /path/to/lexicon-v2
cp config.example.env .env
```
Generate a secret token for your Apps Script writer:
```bash
/opt/homebrew/bin/python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```
Fill in `.env`:
- `GEMINI_API_KEY`: your API key for word analysis
- `KOKORO_URL`: your local Kokoro TTS endpoint (e.g. `http://127.0.0.1:8880/tts` or `http://127.0.0.1:8000/tts`)
- `APPS_SCRIPT_SECRET`: the random token you just generated

### 2. Deploy the Thin Secured Apps Script Writer
1. Open your Google Apps Script project and replace `Code.gs` with `apps_script/Code.gs`.
2. Go to **Project Settings → Script Properties** and add:
   - `LEXICON_SECRET` = *(same value as `APPS_SCRIPT_SECRET` in `.env`)*
3. Click **Deploy → New deployment** (Web App, *Execute as: Me*, *Who has access: Anyone*).
4. Paste the new `/exec` URL into `APPS_SCRIPT_URL` in `.env`.

> Columns in `Lexicon database` are mapped dynamically by **header name** in `apps_script/Code.gs`, so moving columns in Google Sheets will never break writes again.

### 3. Configure Anki Fields
With Anki desktop open (and AnkiConnect installed), run:
```bash
/opt/homebrew/bin/python3 lexicon.py anki-inspect
```
Update `ANKI_DECK`, `ANKI_MODEL`, and either `ANKI_FRONT_FIELD` / `ANKI_BACK_FIELD` / `ANKI_AUDIO_FIELD` or `ANKI_FIELD_MAP_JSON` in `.env`.

### 4. Verify Health & Test End-to-End
```bash
/opt/homebrew/bin/python3 lexicon.py health
/opt/homebrew/bin/python3 lexicon.py capture --text "ephemeral" --notes "test" --source "Terminal"
```

### 5. Update macOS Shortcut
Follow `SHORTCUT_V2.md` to update your macOS Shortcut.

## Bonus: Backfill Local Audio for Previous `"unavailable"` Rows
With your local Kokoro server running:
```bash
/opt/homebrew/bin/python3 lexicon.py backfill-audio \
  mould teeming sycophantic vapid antipathy bedrock coalesce comfortingly yoking memorialise
```
