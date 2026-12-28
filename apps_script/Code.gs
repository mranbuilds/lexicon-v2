/**
 * Lexicon v2 — Thin, Secured, Header-Aware Google Apps Script Writer
 *
 * Setup:
 * 1. Replace your Apps Script Code.gs with this file.
 * 2. Go to Project Settings -> Script Properties and add:
 *      LEXICON_SECRET = <same secret as APPS_SCRIPT_SECRET in local .env>
 * 3. Deploy -> New deployment (or Manage deployments -> New version) as Web App:
 *      Execute as: Me
 *      Who has access: Anyone
 * 4. Paste the /exec URL into APPS_SCRIPT_URL in your local .env.
 */

const CONFIG = {
  SHEET_ID: "YOUR_SHEET_ID",
  INSERT_AT_TOP: true // true = insert new entries at row 2 (newest-first); false = append at bottom
};

// Maps normalized Sheet1 header names (lowercased, trimmed) to entry JSON keys.
// You can reorder columns freely in Google Sheets without breaking writes.
const HEADER_TO_FIELD = {
  "timestamp": "timestamp",
  "category": "category",
  "word/text": "word",
  "word": "word",
  "text": "word",
  "translation": "translation",
  "ipa": "ipa",
  "pronunciation": "ipa",
  "part of speech": "partOfSpeech",
  "literal definition": "literalDefinition",
  "figurative definition": "figurativeDefinition",
  "acedemic context": "academicContext", // matches existing header spelling
  "academic context": "academicContext",
  "synonyms": "synonyms",
  "example": "example",
  "etymology": "etymology",
  "source app": "source",
  "source": "source",
  "notes": "notes",
  "pronunciation url": "pronunciationUrl",
  "audio url": "pronunciationUrl"
};

function getSecret() {
  const secret = PropertiesService.getScriptProperties().getProperty("LEXICON_SECRET");
  if (!secret) {
    throw new Error("Missing LEXICON_SECRET in Script Properties.");
  }
  return secret;
}

function timingSafeEqual(a, b) {
  const s1 = String(a || "");
  const s2 = String(b || "");
  if (s1.length !== s2.length) return false;
  let diff = 0;
  for (let i = 0; i < s1.length; i++) {
    diff |= s1.charCodeAt(i) ^ s2.charCodeAt(i);
  }
  return diff === 0;
}

function jsonOut(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function normalizeHeader(name) {
  return String(name || "").trim().toLowerCase();
}

function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return jsonOut({ status: "Error", message: "Empty request body." });
    }

    const requestData = JSON.parse(e.postData.contents);
    if (!timingSafeEqual(requestData.secret, getSecret())) {
      return jsonOut({ status: "Error", message: "Unauthorized." });
    }

    const entry = requestData.entry;
    if (!entry || !String(entry.word || "").trim()) {
      return jsonOut({ status: "Error", message: "Missing entry.word." });
    }

    const rowIndex = logToSheet(entry);
    return jsonOut({ status: "Success", row: rowIndex, word: entry.word });
  } catch (error) {
    console.error("doPost Error:", error);
    return jsonOut({ status: "Error", message: error.toString() });
  }
}

function logToSheet(entry) {
  const sheet = SpreadsheetApp.openById(CONFIG.SHEET_ID).getSheets()[0];
  const lastCol = sheet.getLastColumn();
  if (lastCol === 0) {
    throw new Error("Sheet1 has no header row.");
  }

  const headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  const timestamp = entry.timestamp || Utilities.formatDate(
    new Date(),
    Session.getScriptTimeZone(),
    "MM/dd/yyyy HH:mm:ss"
  );

  const rowValues = headers.map(h => {
    const field = HEADER_TO_FIELD[normalizeHeader(h)];
    if (!field) return "";
    if (field === "timestamp") return timestamp;
    const val = entry[field];
    return val === undefined || val === null ? "" : val;
  });

  if (CONFIG.INSERT_AT_TOP) {
    const hadDataRows = sheet.getLastRow() >= 2;
    sheet.insertRowBefore(2);
    sheet.getRange(2, 1, 1, lastCol).setValues([rowValues]);
    // Copy formatting from the previous top data row (now row 3) so row 2 doesn't inherit bold header style.
    if (hadDataRows) {
      sheet.getRange(3, 1, 1, lastCol).copyFormatToRange(sheet, 1, lastCol, 2, 2);
    }
    return 2;
  }

  sheet.appendRow(rowValues);
  return sheet.getLastRow();
}

/**
 * Header-aware random word endpoint (optional).
 * If LEXICON_SECRET is passed as ?secret=... (recommended), validates it.
 */
function doGet(e) {
  try {
    const providedSecret = e && e.parameter ? e.parameter.secret : "";
    if (!timingSafeEqual(providedSecret, getSecret())) {
      return jsonOut({ status: "Error", message: "Unauthorized." });
    }

    const sheet = SpreadsheetApp.openById(CONFIG.SHEET_ID).getSheets()[0];
    const data = sheet.getDataRange().getValues();
    if (data.length <= 1) {
      return jsonOut({ error: "No words saved yet." });
    }

    const headers = data.shift().map(normalizeHeader);
    const colOf = (aliases) => {
      for (const a of aliases) {
        const idx = headers.indexOf(a);
        if (idx !== -1) return idx;
      }
      return -1;
    };

    const wordIdx = colOf(["word/text", "word", "text"]);
    const posIdx = colOf(["part of speech"]);
    const defIdx = colOf(["literal definition"]);
    const exIdx = colOf(["example"]);
    const transIdx = colOf(["translation"]);
    const ipaIdx = colOf(["ipa", "pronunciation"]);

    if (wordIdx === -1) {
      return jsonOut({ error: "word/text column not found." });
    }

    const words = data.filter(row => {
      const pos = posIdx !== -1 ? String(row[posIdx] || "") : "";
      return pos !== "Paragraph" && String(row[wordIdx] || "").trim() !== "";
    });

    if (!words.length) {
      return jsonOut({ error: "No words saved yet." });
    }

    const randomRow = words[Math.floor(Math.random() * words.length)];
    return jsonOut({
      word: randomRow[wordIdx],
      translation: transIdx !== -1 ? randomRow[transIdx] : "",
      ipa: ipaIdx !== -1 ? randomRow[ipaIdx] : "",
      definition: defIdx !== -1 ? randomRow[defIdx] : "",
      example: exIdx !== -1 ? randomRow[exIdx] : ""
    });
  } catch (error) {
    return jsonOut({ status: "Error", message: error.toString() });
  }
}
