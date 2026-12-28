import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lexicon


class TestLexiconHelpers(unittest.TestCase):
    def test_clean_text_collapses_newlines_and_spaces(self):
        self.assertEqual(lexicon.clean_text("  thumb\non   the\tscale  "), "thumb on the scale")
        self.assertEqual(lexicon.clean_text("\n\t  "), "")
        self.assertEqual(lexicon.clean_text(None), "")

    def test_load_env_parses_quotes_and_comments(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(
                '# comment\n'
                'GEMINI_API_KEY="secret-key"\n'
                "KOKORO_URL='http://127.0.0.1:8000/tts'\n"
                "export ANKI_DECK=English Vocab\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                cfg = lexicon.load_env(env_file)
            self.assertEqual(cfg["GEMINI_API_KEY"], "secret-key")
            self.assertEqual(cfg["KOKORO_URL"], "http://127.0.0.1:8000/tts")
            self.assertEqual(cfg["ANKI_DECK"], "English Vocab")


class TestCaptureFlow(unittest.TestCase):
    def _mock_gemini_response(self):
        inner = {
            "type": "word",
            "category": "Idioms",
            "pronunciation": "/θʌm ɒn ðə skeɪl/",
            "literalDefinition": "Placing a thumb on a weighing scale.",
            "figurativeDefinition": "To unfairly bias an outcome.",
            "academicContext": "Informal; prefer 'systemic bias'.",
            "partOfSpeech": "idiom",
            "synonyms": ["bias", "rig", "skew"],
            "example": "Critics said they put a thumb on the scale.",
            "etymology": "From dishonest merchants.",
            "translation": "نفوذ غیرمنصفانه",
        }
        return json.dumps(
            {"candidates": [{"content": {"parts": [{"text": json.dumps(inner)}]}}]}
        )

    def test_capture_success_parallel_gemini_kokoro_sheet(self):
        wav_bytes = b"RIFF0000WAVEfmt "
        kokoro_body = json.dumps({"audio_b64": base64.b64encode(wav_bytes).decode("ascii")})
        posted_payloads = []

        def fake_http(url, payload=None, headers=None, timeout=30.0):
            if "generativelanguage.googleapis.com" in url:
                self.assertEqual(headers.get("x-goog-api-key"), "test-gemini-key")
                return 200, self._mock_gemini_response()
            if url.endswith("/tts"):
                self.assertEqual(payload["text"], "thumb on the scale")
                return 200, kokoro_body
            if "script.google.com" in url:
                posted_payloads.append(payload)
                return 200, json.dumps({"status": "Success", "row": 2})
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = dict(lexicon.DEFAULT_CONFIG)
            cfg.update(
                {
                    "GEMINI_API_KEY": "test-gemini-key",
                    "APPS_SCRIPT_URL": "https://script.google.com/macros/s/fake/exec",
                    "APPS_SCRIPT_SECRET": "top-secret",
                    "KOKORO_URL": "http://127.0.0.1:8880/tts",
                    "AUDIO_DIR": tmpdir,
                }
            )
            with mock.patch.object(lexicon, "_http_json", side_effect=fake_http):
                res = lexicon.run_capture(
                    text="thumb\non the scale",
                    notes="saw in article",
                    source="Safari (News)",
                    config=cfg,
                )

            self.assertEqual(res["status"], "Success")
            self.assertEqual(res["word"], "thumb on the scale")
            self.assertEqual(res["translation"], "نفوذ غیرمنصفانه")
            self.assertEqual(res["ipa"], "/θʌm ɒn ðə skeɪl/")
            self.assertTrue(res["audioAvailable"])
            self.assertEqual(res["sheetStatus"], "ok")
            self.assertTrue(Path(res["audioPath"]).is_file())
            self.assertEqual(Path(res["audioPath"]).read_bytes(), wav_bytes)

            self.assertEqual(len(posted_payloads), 1)
            self.assertEqual(posted_payloads[0]["secret"], "top-secret")
            entry = posted_payloads[0]["entry"]
            self.assertEqual(entry["word"], "thumb on the scale")
            self.assertEqual(entry["translation"], "نفوذ غیرمنصفانه")
            self.assertEqual(entry["ipa"], "/θʌm ɒn ðə skeɪl/")
            self.assertEqual(entry["synonyms"], "bias, rig, skew")
            self.assertTrue(entry["pronunciationUrl"].startswith("local:thumb_on_the_scale_"))

    def test_capture_graceful_kokoro_failure(self):
        def fake_http(url, payload=None, headers=None, timeout=30.0):
            if "generativelanguage.googleapis.com" in url:
                return 200, self._mock_gemini_response()
            if url.endswith("/tts"):
                raise ConnectionRefusedError("Connection refused")
            if "script.google.com" in url:
                self.assertEqual(payload["entry"]["pronunciationUrl"], "unavailable")
                return 200, json.dumps({"status": "Success", "row": 2})
            raise AssertionError(f"Unexpected URL: {url}")

        cfg = dict(lexicon.DEFAULT_CONFIG)
        cfg.update(
            {
                "GEMINI_API_KEY": "test-gemini-key",
                "APPS_SCRIPT_URL": "https://script.google.com/macros/s/fake/exec",
                "APPS_SCRIPT_SECRET": "top-secret",
                "TTS_ENGINE": "kokoro",
                "KOKORO_URL": "http://127.0.0.1:8880/tts",
            }
        )
        with mock.patch.object(lexicon, "_http_json", side_effect=fake_http):
            res = lexicon.run_capture(text="mould", config=cfg)

        self.assertEqual(res["status"], "Success")
        self.assertFalse(res["audioAvailable"])
        self.assertIn("Connection refused", res["audioError"])
        self.assertEqual(res["sheetStatus"], "ok")

    def test_auto_tts_falls_back_to_macos_say(self):
        def fake_http(url, payload=None, headers=None, timeout=30.0):
            if "generativelanguage.googleapis.com" in url:
                return 200, self._mock_gemini_response()
            if url.endswith("/tts"):
                raise ConnectionRefusedError("Connection refused")
            if "script.google.com" in url:
                self.assertEqual(payload["entry"]["pronunciationUrl"], "local:mould_1.wav")
                return 200, json.dumps({"status": "Success", "row": 2})
            raise AssertionError(f"Unexpected URL: {url}")

        fake_macos = {
            "audioFile": "mould_1.wav",
            "audioPath": "/tmp/mould_1.wav",
            "audioAvailable": True,
            "audioSource": "macos",
            "audioError": "",
        }
        cfg = dict(lexicon.DEFAULT_CONFIG)
        cfg.update(
            {
                "GEMINI_API_KEY": "test-gemini-key",
                "APPS_SCRIPT_URL": "https://script.google.com/macros/s/fake/exec",
                "APPS_SCRIPT_SECRET": "top-secret",
                "TTS_ENGINE": "auto",
            }
        )
        with mock.patch.object(lexicon, "_http_json", side_effect=fake_http):
            with mock.patch.object(lexicon, "call_macos_say", return_value=fake_macos) as say_mock:
                res = lexicon.run_capture(text="mould", config=cfg)

        self.assertEqual(res["status"], "Success")
        self.assertTrue(res["audioAvailable"])
        self.assertEqual(res["audioSource"], "macos")
        say_mock.assert_called_once()

    def test_capture_rejects_empty_text(self):
        res = lexicon.run_capture(text="   \n  ", config=dict(lexicon.DEFAULT_CONFIG))
        self.assertEqual(res["status"], "Error")


class TestAnkiConnect(unittest.TestCase):
    def test_send_to_anki_default_fields_and_audio(self):
        calls = []

        def fake_http(url, payload=None, headers=None, timeout=10.0):
            calls.append(payload)
            if payload["action"] == "storeMediaFile":
                return 200, json.dumps({"result": payload["params"]["filename"], "error": None})
            if payload["action"] == "addNote":
                return 200, json.dumps({"result": 987654321, "error": None})
            raise AssertionError(f"Unexpected action: {payload}")

        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = Path(tmpdir) / "mould_1.wav"
            wav_path.write_bytes(b"WAVDATA")
            capture_data = {
                "word": "mould",
                "ipa": "/moʊld/",
                "translation": "کپک",
                "partOfSpeech": "noun",
                "definition": "A furry growth of fungus.",
                "figurativeDefinition": "A typical style.",
                "example": "Mold grew on the wall.",
                "notes": "seen in Chrome",
                "audioFile": "mould_1.wav",
                "audioPath": str(wav_path),
            }
            cfg = dict(lexicon.DEFAULT_CONFIG)
            cfg.update({"ANKI_DECK": "Vocab", "ANKI_MODEL": "Basic"})

            with mock.patch.object(lexicon, "_http_json", side_effect=fake_http):
                res = lexicon.send_to_anki(capture_data, config=cfg)

        self.assertEqual(res["status"], "Success")
        self.assertEqual(res["noteId"], 987654321)
        self.assertTrue(res["audioStored"])
        self.assertEqual(calls[0]["action"], "storeMediaFile")
        self.assertEqual(
            calls[0]["params"]["data"],
            base64.b64encode(b"WAVDATA").decode("ascii"),
        )
        note = calls[1]["params"]["note"]
        self.assertEqual(note["deckName"], "Vocab")
        self.assertIn("mould", note["fields"]["Front"])
        self.assertIn("[sound:mould_1.wav]", note["fields"]["Back"])
        self.assertIn("کپک", note["fields"]["Back"])

    def test_send_to_anki_custom_field_map(self):
        calls = []

        def fake_http(url, payload=None, headers=None, timeout=10.0):
            calls.append(payload)
            return 200, json.dumps({"result": 123, "error": None})

        cfg = dict(lexicon.DEFAULT_CONFIG)
        cfg["ANKI_FIELD_MAP_JSON"] = json.dumps(
            {
                "Word": "{word}",
                "IPA": "{ipa}",
                "Translation": "{translation}",
                "Audio": "{audioTag}",
            }
        )
        capture_data = {
            "word": "vapid",
            "ipa": "/ˈvæp.ɪd/",
            "translation": "بی‌روح",
            "audioFile": "vapid_1.wav",
            "audioPath": "",
        }
        with mock.patch.object(lexicon, "_http_json", side_effect=fake_http):
            res = lexicon.send_to_anki(capture_data, config=cfg)

        self.assertEqual(res["status"], "Success")
        self.assertEqual(calls[0]["action"], "addNote")
        fields = calls[0]["params"]["note"]["fields"]
        self.assertEqual(fields["Word"], "vapid")
        self.assertEqual(fields["IPA"], "/ˈvæp.ɪd/")
        self.assertEqual(fields["Translation"], "بی‌روح")
        self.assertEqual(fields["Audio"], "[sound:vapid_1.wav]")


class TestCLI(unittest.TestCase):
    def test_stdin_json_dry_run(self):
        stdin_payload = json.dumps(
            {"text": "thumb\non the scale", "notes": "note", "source": "PDF Expert"}
        )
        stdout_buf = io.StringIO()
        with mock.patch.object(lexicon.sys, "stdin", io.StringIO(stdin_payload)):
            with mock.patch.object(lexicon.sys, "stdout", stdout_buf):
                rc = lexicon.main(["capture", "--stdin-json", "--dry-run"])
        self.assertEqual(rc, 0)
        out = json.loads(stdout_buf.getvalue())
        self.assertEqual(out["status"], "Success")
        self.assertEqual(out["word"], "thumb on the scale")
        self.assertEqual(out["source"], "PDF Expert")


class TestInteractiveMode(unittest.TestCase):
    def test_empty_text_exits_quietly(self):
        with mock.patch.object(lexicon, "_mac_prompt_text") as prompt_mock:
            res = lexicon.run_interactive("   \n ", source="Safari")
        self.assertEqual(res["status"], "Cancelled")
        prompt_mock.assert_not_called()

    def test_cancel_notes_skips_capture(self):
        with mock.patch.object(lexicon, "_mac_prompt_text", return_value=None):
            with mock.patch.object(lexicon, "run_capture") as cap_mock:
                res = lexicon.run_interactive("mould", source="Chrome")
        self.assertEqual(res["status"], "Cancelled")
        cap_mock.assert_not_called()

    def test_save_and_skip_anki(self):
        fake_capture = {
            "status": "Success",
            "word": "mould",
            "ipa": "/moʊld/",
            "translation": "کپک",
            "definition": "A furry growth.",
            "sheetStatus": "ok",
            "audioAvailable": True,
        }
        with mock.patch.object(lexicon, "_mac_prompt_text", return_value="my note"):
            with mock.patch.object(lexicon, "run_capture", return_value=fake_capture):
                with mock.patch.object(lexicon, "_is_anki_running", return_value=True):
                    with mock.patch.object(lexicon, "_mac_choose_button", return_value="Skip Anki"):
                        with mock.patch.object(lexicon, "send_to_anki") as anki_mock:
                            with mock.patch.object(lexicon, "_mac_notify") as notify_mock:
                                res = lexicon.run_interactive("mould", source="Chrome")
        self.assertEqual(res["status"], "Success")
        anki_mock.assert_not_called()
        notify_mock.assert_called_once()

    def test_save_and_send_to_anki(self):
        fake_capture = {
            "status": "Success",
            "word": "mould",
            "ipa": "/moʊld/",
            "translation": "کپک",
            "definition": "A furry growth.",
            "sheetStatus": "ok",
            "audioAvailable": True,
            "audioSource": "macos",
        }
        with mock.patch.object(lexicon, "_mac_prompt_text", return_value=""):
            with mock.patch.object(lexicon, "run_capture", return_value=fake_capture):
                with mock.patch.object(lexicon, "_is_anki_running", return_value=True):
                    with mock.patch.object(lexicon, "_mac_choose_button", return_value="Send to Anki"):
                        with mock.patch.object(
                            lexicon, "send_to_anki", return_value={"status": "Success", "noteId": 42}
                        ) as anki_mock:
                            with mock.patch.object(lexicon, "_mac_notify") as notify_mock:
                                res = lexicon.run_interactive("mould", source="Chrome")
        self.assertEqual(res["status"], "Success")
        self.assertEqual(res["anki"]["noteId"], 42)
        anki_mock.assert_called_once()
        notify_mock.assert_called_once()

    def test_interactive_without_anki_shows_done_and_play_audio(self):
        fake_capture = {
            "status": "Success",
            "word": "mould",
            "ipa": "/moʊld/",
            "translation": "کپک",
            "definition": "A furry growth.",
            "sheetStatus": "ok",
            "audioAvailable": True,
            "audioSource": "macos",
            "audioPath": "/tmp/mould.wav",
        }
        with mock.patch.object(lexicon, "_mac_prompt_text", return_value=""):
            with mock.patch.object(lexicon, "run_capture", return_value=fake_capture):
                with mock.patch.object(lexicon, "_is_anki_running", return_value=False):
                    with mock.patch.object(
                        lexicon, "_mac_choose_button", side_effect=["Play Audio", "Done"]
                    ) as choose_mock:
                        with mock.patch.object(lexicon, "_play_audio") as play_mock:
                            with mock.patch.object(lexicon, "send_to_anki") as anki_mock:
                                with mock.patch.object(lexicon, "_mac_notify") as notify_mock:
                                    res = lexicon.run_interactive("mould", source="Chrome")
        self.assertEqual(res["status"], "Success")
        self.assertEqual(choose_mock.call_count, 2)
        self.assertEqual(choose_mock.call_args_list[0].args[2], ["Play Audio", "Done"])
        play_mock.assert_called_once_with("/tmp/mould.wav")
        anki_mock.assert_not_called()
        notify_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
