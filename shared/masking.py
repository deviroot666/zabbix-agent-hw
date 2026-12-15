"""Masking applied to every text an MCP server returns (zabbix history values, log lines).

Masks: secrets in key=value form, Bearer tokens, Anthropic keys, JWTs, AWS access keys,
private key material, credentials inside URLs, and public IPv4 addresses.
Private, loopback and link-local IPv4 addresses are kept because they help diagnosis.
"""
from __future__ import annotations

import ipaddress
import re

_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(authorization:\s*bearer\s+)\S+"), r"\1****"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1****"),
    (re.compile(
        r"(?i)(password|passwd|pwd|secret|client_secret|token|access_token|api[_-]?key|access[_-]?key)"
        r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1\2****"),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]+"), "sk-ant-****"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[jwt]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA****"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
     "[private key]"),
    (re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1****:****@"),
]
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_BASE64_LINE = re.compile(r"^[A-Za-z0-9+/]{60,}={0,2}$")  # body lines of a key block


def _mask_ip(m: re.Match[str]) -> str:
    try:
        ip = ipaddress.IPv4Address(m.group(1))
    except ValueError:
        return m.group(1)  # not an address (e.g. 999.1.1.1)
    return "[public-ip]" if ip.is_global else m.group(1)


def mask(text: str) -> str:
    for pat, repl in _RULES:
        text = pat.sub(repl, text)
    text = _IPV4.sub(_mask_ip, text)
    if _BASE64_LINE.match(text.strip()):
        return "[base64 data]"
    return text
