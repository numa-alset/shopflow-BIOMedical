"""Remove credentials and customer emails from text before it is logged or stored."""

import re

_RULES = (
    # Shopify access tokens and app secrets (shpat_, shpca_, shpss_, shppa_, shpua_).
    (re.compile(r"\bshp(?:at|ca|ss|pa|ua)_[A-Za-z0-9]+"), "[redacted]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [redacted]"),
    # Slack tokens and incoming-webhook URLs (V2-18): the URL itself is the secret.
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]+"), "[redacted]"),
    (re.compile(r"https://hooks\.slack\.com/[^\s'\"]+"), "https://hooks.slack.com/[redacted]"),
    (
        re.compile(
            r"(?i)\b(access_token|client_secret|password|secret|api_key|token)"
            r"(['\"]?\s*[:=]\s*['\"]?)[^\s'\",&}]+"
        ),
        r"\1\2[redacted]",
    ),
    (re.compile(r"(?i)(x-shopify-access-token['\"]?\s*[:=]\s*['\"]?)[^\s'\",}]+"), r"\1[redacted]"),
    # Customer personal data (GDPR): never in logs or stored error text.
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
)


def redact(text):
    """Return ``text`` with secrets and email addresses replaced."""
    text = str(text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text
