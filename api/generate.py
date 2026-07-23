"""
Vercel serverless function: POST /api/generate

Validates a password + the 6 brief fields, then calls the Anthropic Messages API
using SKILL.md as the system prompt. The API key and app password are read from
Vercel environment variables — never exposed to the browser.

Vercel's Python runtime looks for a `BaseHTTPRequestHandler` subclass named `handler`.
"""

import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-5"

# The 6 brief fields, in the required order: (json key, human label)
FIELDS = [
    ("brand", "Brand or product name"),
    ("niche", "Niche/industry"),
    ("audience", "Target audience"),
    ("buying_idea", "Why should they take interest in the offer (the buying idea)"),
    ("end_result", "Imaginable end result"),
    ("usp", "Offer USP"),
]


def read_skill_prompt():
    """Load SKILL.md, trying the paths it may live at in the Vercel bundle."""
    candidates = [
        os.path.join(os.path.dirname(__file__), "..", "SKILL.md"),
        os.path.join(os.getcwd(), "SKILL.md"),
        "SKILL.md",
    ]
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            continue
    raise FileNotFoundError("SKILL.md not found in the deployment bundle")


def build_user_message(data):
    lines = [
        "Write ADDA marketing copy from the brief below. Treat every answer as "
        "final — do not ask clarifying questions or request more detail; generate "
        "the copy directly.",
        "",
        "BRIEF:",
    ]
    for key, label in FIELDS:
        lines.append(f"- {label}: {str(data[key]).strip()}")
    lines.append("")
    lines.append(
        "Output the copy in the exact Attention / Demand / Description / Action "
        "structure defined in your instructions, keeping each labeled section."
    )
    return "\n".join(lines)


def call_anthropic(system_prompt, user_message):
    """Call the Messages API. Returns (copy_text, error_string)."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return None, (
            "Server is missing ANTHROPIC_API_KEY. Add it in the Vercel project "
            "settings (Environment Variables) and redeploy."
        )

    model = os.environ.get("ANTHROPIC_MODEL", "").strip() or DEFAULT_MODEL
    payload = {
        "model": model,
        "max_tokens": 4000,
        # Copywriting doesn't need extended thinking; disabling it frees the whole
        # token budget for the copy (prevents mid-sentence truncation, esp. in
        # Chinese) and makes each generation faster and cheaper.
        "thinking": {"type": "disabled"},
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_message}],
    }

    req = urllib.request.Request(
        ANTHROPIC_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:
            pass
        msg = f"Anthropic API error (HTTP {exc.code})"
        if detail:
            msg += f": {detail}"
        return None, msg
    except urllib.error.URLError as exc:
        return None, f"Could not reach the Anthropic API: {exc.reason}"
    except Exception as exc:
        return None, f"Unexpected error calling the Anthropic API: {exc}"

    parts = [b["text"] for b in body.get("content", []) if b.get("type") == "text" and b.get("text")]
    text = "\n".join(parts).strip()
    if not text:
        return None, "The model returned an empty response. Please try again."
    return text, None


class handler(BaseHTTPRequestHandler):
    def _send_json(self, status, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b""
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, TypeError):
            self._send_json(400, {"error": "Invalid request body."})
            return

        if not isinstance(data, dict):
            self._send_json(400, {"error": "Invalid request body."})
            return

        # Password gate — APP_PASSWORD must be configured, and must match.
        expected = os.environ.get("APP_PASSWORD", "")
        if not expected:
            self._send_json(500, {"error": "Server is not configured with APP_PASSWORD."})
            return
        if str(data.get("password", "")) != expected:
            self._send_json(401, {"error": "Incorrect password."})
            return

        missing = [label for key, label in FIELDS if not str(data.get(key, "")).strip()]
        if missing:
            self._send_json(400, {"error": "Please fill in all fields: " + "; ".join(missing)})
            return

        try:
            system_prompt = read_skill_prompt()
        except OSError:
            self._send_json(500, {"error": "Server could not load SKILL.md (system prompt)."})
            return

        copy_text, error = call_anthropic(system_prompt, build_user_message(data))
        if error:
            self._send_json(502, {"error": error})
            return
        self._send_json(200, {"copy": copy_text})

    def do_GET(self):
        # Simple health check; the real UI is the static index.html at "/".
        self._send_json(200, {"ok": True})
