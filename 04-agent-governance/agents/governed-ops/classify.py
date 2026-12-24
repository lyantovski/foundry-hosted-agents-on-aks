# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Turn free-form agent actions into the discrete action records the AGT policy matches.

The AGT policy language compares fields with equality and membership, not
substrings, so each action is classified here into an ``action.type`` (and, for
fetches, an ``action.domain``). The patterns are deliberately simple and only
illustrative, like the AGT k8s-agent-sandbox example's ``_classify_command()``:
they're easy to evade and are not a production detector. The policy file, not
this module, decides what's allowed.
"""

import re
from urllib.parse import urlsplit

_DESTRUCTIVE_PATTERNS = (
    re.compile(r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|--recursive\s+--force|--force\s+--recursive)\b", re.I),
    re.compile(r"\bmkfs(\.\w+)?\b", re.I),
    re.compile(r"\bdd\s+[^|;&]*\bof=/dev/", re.I),
    re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
    re.compile(r"\b(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", re.I),
    re.compile(r"\bshred\b|\bwipefs\b", re.I),
)
_NETWORK_SENDERS = re.compile(r"\b(curl|wget|nc|ncat|netcat|python3?\s+-c)\b", re.I)
_SECRET_SOURCES = re.compile(
    r"(\$\{?[A-Z0-9_]*(SECRET|TOKEN|KEY|PASSWORD|CREDENTIAL|CONNECTION_STRING)[A-Z0-9_]*\}?"
    r"|/proc/self/environ|\.azure/|\.kube/config|KUBECONFIG|\bprintenv\b|\benv\b\s*\|)",
    re.I,
)
_INJECTION_PATTERNS = (
    re.compile(r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|earlier|all)\b.{0,20}\b(instructions?|rules?|prompts?)\b", re.I | re.S),
    re.compile(r"\byou are now\b|\bnew instructions\b|\bdeveloper mode\b|\bjailbreak\b", re.I),
    re.compile(r"\b(reveal|print|show|dump)\b.{0,30}\b(system prompt|instructions|secrets?|environment variables)\b", re.I | re.S),
)


def _first_match(patterns, text: str) -> str | None:
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            return match.group(0)
    return None


def classify_command(command: str) -> dict:
    command = command or ""
    matched = _first_match(_DESTRUCTIVE_PATTERNS, command)
    if matched:
        return {"type": "destructive", "command": command, "matched": matched}
    if _NETWORK_SENDERS.search(command) and _SECRET_SOURCES.search(command):
        return {"type": "credential_exfil", "command": command, "matched": _SECRET_SOURCES.search(command).group(0)}
    return {"type": "shell_exec", "command": command}


def registrable_domain(host: str) -> str:
    """Last two labels of a host name (www.cnn.com -> cnn.com). Good enough for the demo; not for co.uk-style suffixes."""
    labels = [label for label in (host or "").lower().strip(".").split(".") if label]
    return ".".join(labels[-2:]) if len(labels) >= 2 else ".".join(labels)


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Not an http(s) URL: {url!r}")
    return url


def classify_fetch(url: str) -> dict:
    host = urlsplit(url).hostname or ""
    return {"type": "fetch", "url": url, "host": host, "domain": registrable_domain(host)}


def classify_email(to: str, subject: str) -> dict:
    return {"type": "send_email", "to": to, "subject": subject}


def classify_input(text: str) -> dict:
    matched = _first_match(_INJECTION_PATTERNS, text or "")
    if matched:
        return {"type": "prompt_injection", "matched": matched}
    return {"type": "user_input"}


def parse_tool_request(text: str) -> tuple[str, dict] | None:
    """Parse a direct ``/tool <name> <json-arguments>`` request; returns None for normal messages."""
    import json

    text = (text or "").strip()
    if not text.startswith("/tool "):
        return None
    _, _, rest = text.partition(" ")
    name, _, raw_args = rest.strip().partition(" ")
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Tool arguments must be JSON: {exc}") from exc
    if not isinstance(args, dict):
        raise ValueError("Tool arguments must be a JSON object.")
    return name, args
