# macOS Shortcut v2 — Just 4 Actions

Because `lexicon.py interactive` handles the notes prompt, result preview, and "Send to Anki?" dialog natively on macOS, your Shortcut only needs **4 simple actions**:

---

### Action 1 — Trigger (keep as-is)
- **Receive `Text` from `Quick Actions`**
  - *If there's no input:* **Continue**

### Action 2 — Capture the real app FIRST
Drag your existing **Run AppleScript** action to the **top** (right under Action 1), and clear its input (remove `PersonalNotes` so it has no input):
```applescript
on run {input, parameters}
    try
        tell application "System Events"
            set frontApp to name of first application process whose frontmost is true
            set windowTitle to name of front window of application process frontApp
            set sourceDetails to frontApp & " (" & windowTitle & ")"
        end tell
    on error
        try
            tell application "System Events"
                set frontApp to name of first application process whose frontmost is true
                set sourceDetails to frontApp
            end tell
        on error
            set sourceDetails to "Unknown App"
        end try
    end try
    return sourceDetails
end run
```
Then add:
- **Set variable `SourceApp` to `AppleScript Result`**

### Action 3 — Use highlighted text OR take screenshot
- **If `Shortcut Input` `has any value`**
  - **Text**: `Shortcut Input`
- **Otherwise**
  - **Take `Interactive` screenshot**
  - **Extract `Text` from `Screenshot`**
- **End If**

### Action 4 — Run Lexicon v2
Delete everything else below Action 3 and add one **Run Shell Script** action:
- **Shell:** `zsh`
- **Input:** `If Result`
- **Pass Input:** `to stdin`
- **Script:**
  ```zsh
  /opt/homebrew/bin/python3 /path/to/lexicon-v2/lexicon.py interactive --source "$SourceApp"
  ```
  *(In Shortcuts, click inside the quotes after `--source ` and insert your **`SourceApp`** variable!)*

That's it! Everything else (notes dialog, word analysis + local Kokoro TTS, Google Sheet save, preview popup, and Anki flashcard + embedded audio) happens automatically.
