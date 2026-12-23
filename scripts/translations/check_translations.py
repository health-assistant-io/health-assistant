#!/usr/bin/env python3
r"""Neuronection family translation manager — canonical, config-driven.

One implementation for all family repos. Zero dependencies (Python 3.11+
stdlib only): talks to any OpenAI-compatible /chat/completions endpoint via
urllib, so no venv is required. All repo-specific facts live in
``translations.toml`` next to this script:

    [project]
    name = "App Name"

    [source]
    locale = "en"                       # source of truth

    [dictionaries]
    dir = "src/i18n/dictionaries"       # relative to the repo root
    format = "json"                     # json | ts
    locales = ["el", "de"]              # omit to auto-detect files in dir

    [prompts]
    dir = "scripts/translations/prompts"  # repo-local prompts/glossaries (optional)

    [llm]                               # defaults; secrets stay in .env
    temperature = 0.3
    batch_size = 20
    batch_max_chars = 8000
    concurrency = 3

    [locales.el]                        # optional display names
    name = "Greek"

Glossary/instruction layering (later wins, per term):
    glossary.json            → repo-global terms
    glossary.<locale>.json   → repo-locale terms (overrides global)
    instructions/global.md   → applied to every locale
    instructions/<locale>.md → locale-specific guidance

Commands (gate by default, like the family CI convention):

    check_translations.py                     # gate: exit 1 on missing/extra keys
    check_translations.py --config PATH       # load an alternate translations.toml
    check_translations.py --locale el         # check one locale only
    check_translations.py --fix               # LLM-translate missing keys (print)
    check_translations.py --fix --apply       # write results into the dictionaries
    check_translations.py --review            # LLM quality-review (print)
    check_translations.py --review --apply    # apply only entries marked "improved"
    check_translations.py --estimate          # offline token/USD estimate for --fix
    check_translations.py --doctor [--probe]  # redacted env/config health check
    check_translations.py --self-test         # offline self-tests (no config needed)
    check_translations.py --list-locales      # show source + target locales with key counts
    check_translations.py --add-locale fr --name French [--translate]
                                              # create + register a locale; --translate
                                              # fills it immediately (writes unless --dry-run)
    check_translations.py --init-env          # create .env or append only the missing
                                              # TRANSLATION_* fields (never overwrites)

Shared flags: --locale, --apply, --dry-run, --batch-size, --concurrency,
--verbose/-v, --quiet/-q, --config PATH, --allow-localhost-http.

Environment (or .env in the repo root) for --fix/--review:
    TRANSLATION_API_KEY      API key for the OpenAI-compatible provider
    TRANSLATION_BASE_URL     default https://api.openai.com/v1
    TRANSLATION_MODEL        model name
    TRANSLATION_TEMPERATURE  set empty for models that reject temperature
    TRANSLATION_SEND_TEMPERATURE  0|1 sentinel (overrides model detection)
    TRANSLATION_REASONING    optional reasoning_effort (none..max)
    TRANSLATION_REASONING_FIX / _REVIEW  per-command reasoning effort
    TRANSLATION_TIMEOUT, TRANSLATION_MAX_TOKENS, TRANSLATION_MAX_TOKENS_PARAM,
    TRANSLATION_BATCH_SIZE, TRANSLATION_BATCH_MAX_CHARS, TRANSLATION_CONCURRENCY,
    TRANSLATION_RETRIES, TRANSLATION_PRICE_IN, TRANSLATION_PRICE_OUT,
    TRANSLATION_MAX_RESPONSE_BYTES, TRANSLATION_CONFIG

Exit codes: 0 success · 1 usage/config error or failed gate · 2 run completed
but some translations failed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import io
import json
import logging
import math
import os
import random
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Iterator

logger = logging.getLogger("translations")

TEMPLATE_VERSION = "1.6.0"

LOCALE_CODE_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")

ENV_REQUIRED_KEYS = ("TRANSLATION_API_KEY", "TRANSLATION_BASE_URL", "TRANSLATION_MODEL")

KNOWN_ENV_KEYS = {
    "TRANSLATION_API_KEY",
    "TRANSLATION_BASE_URL",
    "TRANSLATION_MODEL",
    "TRANSLATION_TEMPERATURE",
    "TRANSLATION_SEND_TEMPERATURE",
    "TRANSLATION_REASONING",
    "TRANSLATION_REASONING_FIX",
    "TRANSLATION_REASONING_REVIEW",
    "TRANSLATION_TIMEOUT",
    "TRANSLATION_MAX_TOKENS",
    "TRANSLATION_MAX_TOKENS_PARAM",
    "TRANSLATION_BATCH_SIZE",
    "TRANSLATION_BATCH_MAX_CHARS",
    "TRANSLATION_CONCURRENCY",
    "TRANSLATION_RETRIES",
    "TRANSLATION_PRICE_IN",
    "TRANSLATION_PRICE_OUT",
    "TRANSLATION_MAX_RESPONSE_BYTES",
    "TRANSLATION_ALLOW_LOCALHOST_HTTP",
    "TRANSLATION_CONFIG",
}

VALID_REASONING = ("none", "low", "medium", "high", "xhigh", "max")

ENV_FRESH_BLOCK = """\
# --- Translation manager (scripts/translations/check_translations.py) — fill in values ---
TRANSLATION_API_KEY=
TRANSLATION_BASE_URL=https://api.openai.com/v1
TRANSLATION_MODEL=
TRANSLATION_REASONING_FIX=none
TRANSLATION_REASONING_REVIEW=low
TRANSLATION_MAX_TOKENS=8192
# Optional overrides (uncomment to change the translations.toml defaults):
# TRANSLATION_TEMPERATURE=0.3
# TRANSLATION_SEND_TEMPERATURE=1
# TRANSLATION_REASONING=
# TRANSLATION_TIMEOUT=60
# TRANSLATION_MAX_TOKENS_PARAM=max_completion_tokens
# TRANSLATION_BATCH_SIZE=20
# TRANSLATION_BATCH_MAX_CHARS=8000
# TRANSLATION_CONCURRENCY=3
# TRANSLATION_RETRIES=3
"""

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_FAILED = 2

BRAND_NOTE = (
    "NEVER translate brand/product names: Neuronection, Health Assistant, "
    "Career Assistant, Study Assistant, Desktop Assistant, GitHub, Docker, "
    "OpenAI, OpenRouter, Ollama, LM Studio, Whisper, LangChain, Apache-2.0, GHCR."
)

# --------------------------------------------------------------------------- #
# CLDR plural parity — the Python gate's authoritative table.
# --------------------------------------------------------------------------- #
# Closed supported set. An unknown locale is an error, never a silent
# one/other fallback (that would under-gate Arabic).
PLURAL_CATEGORIES: dict[str, tuple[str, ...]] = {
    "en": ("one", "other"),
    "de": ("one", "other"),
    "el": ("one", "other"),
    "es": ("one", "many", "other"),
    "fr": ("one", "many", "other"),
    "it": ("one", "many", "other"),
    "pt-BR": ("one", "many", "other"),
    "pl": ("one", "few", "many", "other"),
    "tr": ("one", "other"),
    "hu": ("one", "other"),
    "ro": ("one", "few", "other"),
    "zh-Hans": ("other",),
    "ja": ("other",),
    "ko": ("other",),
    "ar": ("zero", "one", "two", "few", "many", "other"),
}

# One count per category that actually selects it (measured with
# Intl.PluralRules on Node 26; the naive "other = 2" is wrong for pl and fr).
PLURAL_EXAMPLES: dict[str, dict[str, int | float]] = {
    "en": {"one": 1, "other": 2},
    "de": {"one": 1, "other": 2},
    "el": {"one": 1, "other": 2},
    "es": {"one": 1, "many": 1000000, "other": 2},
    "fr": {"one": 1, "many": 1000000, "other": 2},
    "it": {"one": 1, "many": 1000000, "other": 2},
    "pt-BR": {"one": 1, "many": 1000000, "other": 2},
    "pl": {"one": 1, "few": 2, "many": 5, "other": 1.5},
    "tr": {"one": 1, "other": 2},
    "hu": {"one": 1, "other": 2},
    "ro": {"one": 1, "few": 2, "other": 20},
    "zh-Hans": {"other": 1},
    "ja": {"other": 1},
    "ko": {"other": 1},
    "ar": {
        "zero": 0,
        "one": 1,
        "two": 2,
        "few": 3,
        "many": 11,
        "other": 100,
    },
}

# Runtime selection matrix used by the self-test. Verified with
# `Intl.PluralRules(locale).select(count)` on Node 26.13.1.
PLURAL_COUNTS: tuple[int | float, ...] = (0, 1, 2, 3, 5, 11, 100, 1.5, 1000000)
PLURAL_SELECT_MATRIX: dict[str, tuple[str, ...]] = {
    "en": ("other", "one", "other", "other", "other", "other", "other", "other", "other"),
    "de": ("other", "one", "other", "other", "other", "other", "other", "other", "other"),
    "el": ("other", "one", "other", "other", "other", "other", "other", "other", "other"),
    "es": ("other", "one", "other", "other", "other", "other", "other", "other", "many"),
    "fr": ("one", "one", "other", "other", "other", "other", "other", "one", "many"),
    "it": ("other", "one", "other", "other", "other", "other", "other", "other", "many"),
    "pt-BR": ("one", "one", "other", "other", "other", "other", "other", "one", "many"),
    "pl": ("many", "one", "few", "few", "many", "many", "many", "other", "many"),
    "tr": ("other", "one", "other", "other", "other", "other", "other", "other", "other"),
    "hu": ("other", "one", "other", "other", "other", "other", "other", "other", "other"),
    "ro": ("few", "one", "few", "few", "few", "few", "other", "few", "other"),
    "zh-Hans": ("other",) * 9,
    "ja": ("other",) * 9,
    "ko": ("other",) * 9,
    "ar": ("zero", "one", "two", "few", "few", "many", "other", "other", "other"),
}

PLURAL_SUFFIXES = ("zero", "one", "two", "few", "many", "other")

# --------------------------------------------------------------------------- #
# Security / transport / guard constants
# --------------------------------------------------------------------------- #

URL_RE = re.compile(r"https?://[^\s<>\"')\]}，。、；：！？（）【】《》“”‘’]+", re.I)
UNSAFE_SCHEME_RE = re.compile(r"\b(?:javascript|data|vbscript):[^\s<>\"')\]]*", re.I)
SCHEME_RELATIVE_RE = re.compile(r"(?<!:)\/\/[^\s<>\"')\]]+")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
BIDI_RE = re.compile(r"[\u202A-\u202E\u2066-\u2069]")
ZERO_WIDTH_RE = re.compile(r"[\u200B-\u200F\u2060\uFEFF]")
CONTROL_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F]")

MAX_LENGTH_FACTOR = 4.0
MAX_LENGTH_ABS = 400
DEFAULT_MAX_RESPONSE_BYTES = 2_000_000
DEFAULT_BATCH_MAX_CHARS = 8000
DEFAULT_PRICE_IN = 0.10
DEFAULT_PRICE_OUT = 0.50
PROMPT_PREFIX_TOKENS = 2000
OUTPUT_TOKENS_PER_KEY = 30
RETRY_ALLOWANCE = 1.15


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

class Config:
    def __init__(self, root: Path, raw: dict[str, Any], path: Path | None = None):
        self.root = root
        self.path = path
        self.project = raw.get("project", {}).get("name", "Neuronection app")
        self.source = raw.get("source", {}).get("locale", "en")
        dicts = raw.get("dictionaries", {})
        self.dict_dir = root / dicts.get("dir", "src/i18n/dictionaries")
        self.dict_format = dicts.get("format", "json")
        if self.dict_format not in ("json", "ts"):
            sys.exit(f"Error: [dictionaries].format must be 'json' or 'ts', got '{self.dict_format}'")
        self.locales = dicts.get("locales") or None
        self.planned_locales = dicts.get("planned") or None
        prompts = raw.get("prompts", {})
        self.prompts_dir = root / prompts.get("dir") if prompts.get("dir") else None
        llm = raw.get("llm", {})
        self.temperature = llm.get("temperature", 0.3)
        self.timeout = llm.get("timeout", 60)
        self.max_tokens = llm.get("max_tokens", 8192)
        self.max_tokens_param = llm.get("max_tokens_param")
        self.batch_size = llm.get("batch_size", 20)
        self.batch_max_chars = llm.get("batch_max_chars", DEFAULT_BATCH_MAX_CHARS)
        self.concurrency = llm.get("concurrency", 3)
        self.retries = llm.get("retries", 3)
        self.price_in = llm.get("price_in_per_mtok", DEFAULT_PRICE_IN)
        self.price_out = llm.get("price_out_per_mtok", DEFAULT_PRICE_OUT)
        self.max_response_bytes = llm.get("max_response_bytes", DEFAULT_MAX_RESPONSE_BYTES)
        self.fail_on_extra = raw.get("gate", {}).get("fail_on_extra", True)
        self.locale_names = {
            code: (meta.get("name") or code)
            for code, meta in raw.get("locales", {}).items()
        }

    def name_of(self, locale: str) -> str:
        return self.locale_names.get(locale, locale)

    def dict_path(self, locale: str) -> Path:
        return self.dict_dir / f"{locale}.{'ts' if self.dict_format == 'ts' else 'json'}"


def load_config(config_path: str | None = None) -> Config:
    if config_path:
        cfg_path = Path(config_path).expanduser()
        root = cfg_path.resolve().parent
    else:
        cfg_path = Path(__file__).resolve().with_name("translations.toml")
        root = Path(__file__).resolve().parents[2]
    if not cfg_path.is_file():
        sys.exit(f"Error: config not found at {cfg_path} (copy translations.toml.example)")
    with open(cfg_path, "rb") as fh:
        raw = tomllib.load(fh)
    return Config(root, raw, cfg_path)


# --------------------------------------------------------------------------- #
# Dotenv parser (portable; no python-dotenv)
# --------------------------------------------------------------------------- #

def _parse_env_value(rest: str) -> str:
    rest = rest.strip()
    if rest[:1] in ("'", '"'):
        quote = rest[0]
        out: list[str] = []
        i = 1
        while i < len(rest):
            ch = rest[i]
            if quote == '"' and ch == "\\" and i + 1 < len(rest):
                nxt = rest[i + 1]
                out.append({"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "'": "'"}.get(nxt, nxt))
                i += 2
                continue
            if ch == quote:
                return "".join(out)
            out.append(ch)
            i += 1
        return "".join(out)
    m = re.search(r"\s+#", rest)
    if m:
        rest = rest[: m.start()]
    return rest.strip()


def parse_dotenv(text: str, strict: bool = False) -> dict[str, str]:
    """Parse .env content: BOM, CRLF, ``export``, quotes, inline comments."""
    values: dict[str, str] = {}
    for lineno, raw_line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not m:
            if strict and "TRANSLATION_" in line:
                name_m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", line)
                variable = name_m.group(1) if name_m else "TRANSLATION_*"
                raise ValueError(f"unparseable {variable} on line {lineno}")
            continue
        values[m.group(1)] = _parse_env_value(m.group(2))
    return values


def load_env(root: Path) -> dict[str, str]:
    env_file = root / ".env"
    if not env_file.is_file():
        return {}
    try:
        values = parse_dotenv(env_file.read_text(encoding="utf-8", errors="replace"), strict=True)
    except ValueError as exc:
        sys.exit(f"Error: {exc}")
    for key, value in values.items():
        if key not in os.environ:
            os.environ[key] = value
    return values


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, default)
    return value if value not in (None, "") else default


def env_number(name: str, default: float) -> float:
    raw = env(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        sys.exit(f"Error: {name} must be a number, got '{raw}'")


def env_bool(name: str, default: bool | None = None) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


# --------------------------------------------------------------------------- #
# Dictionary I/O — .json and .ts, one representation: flat "dotted.numeric" keys
# --------------------------------------------------------------------------- #

def read_nested(cfg: Config, locale: str) -> Any:
    path = cfg.dict_path(locale)
    if not path.is_file():
        sys.exit(f"Error: dictionary not found at {path}")
    text = path.read_text(encoding="utf-8")
    if cfg.dict_format == "json":
        return json.loads(text)
    return parse_ts_object(text, locale)


def read_dict(cfg: Config, locale: str) -> dict[str, str]:
    return flatten(read_nested(cfg, locale))


def read_dict_or_empty(cfg: Config, locale: str) -> dict[str, str]:
    return read_dict(cfg, locale) if cfg.dict_path(locale).is_file() else {}


def flatten_values(obj: Any, prefix: str = "") -> dict[str, Any]:
    """flatten() that keeps the original leaf types (numbers/booleans survive)."""
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            out.update(flatten_values(v, key))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(flatten_values(v, f"{prefix}.{i}"))
    else:
        out[prefix] = obj
    return out


def flatten(obj: Any, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            out.update(flatten(v, key))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(flatten(v, f"{prefix}.{i}"))
    else:
        out[prefix] = "" if obj is None else str(obj)
    return out


def unflatten(flat: dict[str, str]) -> Any:
    root: Any = {}
    for key, value in flat.items():
        parts = key.split(".")
        node = root
        for i, part in enumerate(parts):
            if isinstance(node, list):
                idx = int(part)
                while len(node) <= idx:
                    node.append(None)
                if i == len(parts) - 1:
                    node[idx] = value
                else:
                    if node[idx] is None:
                        node[idx] = {} if not parts[i + 1].isdigit() else []
                    node = node[idx]
            else:
                if i == len(parts) - 1:
                    node[part] = value
                else:
                    nxt = parts[i + 1]
                    child = node.get(part)
                    if not isinstance(child, (dict, list)):
                        node[part] = [] if nxt.isdigit() else {}
                    node = node[part]
    normalize_arrays(root)
    return root


def normalize_arrays(node: Any) -> None:
    if isinstance(node, dict):
        for k, v in list(node.items()):
            normalize_arrays(v)
            if isinstance(v, dict) and v and all(kk.isdigit() for kk in v):
                items = [v[str(i)] for i in range(len(v))]
                if all(str(i) in v for i in range(len(items))):
                    node[k] = items
    elif isinstance(node, list):
        for item in node:
            normalize_arrays(item)


def deep_merge(base: dict, extra: dict) -> dict:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def overlay_translations(data: Any, translations: dict[str, str]) -> Any:
    """Type-preserving overlay of flat translation strings onto a nested dict.

    Existing leaves keep their type unless explicitly translated (so numeric /
    boolean leaves survive --apply unchanged); translation keys whose path is
    absent from the structure are added as new string leaves.
    """
    seen: set[str] = set()

    def walk(node: Any, prefix: str) -> Any:
        if isinstance(node, dict):
            return {k: walk(v, f"{prefix}.{k}" if prefix else str(k)) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, f"{prefix}.{i}") for i, v in enumerate(node)]
        seen.add(prefix)
        return translations[prefix] if prefix in translations else node

    merged = walk(data, "")
    pending = {k: v for k, v in translations.items() if k not in seen}
    if pending:
        merged = deep_merge(merged, unflatten(pending))
    return merged


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Unique temp name, flush + fsync, atomic replace. Never leave a temp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def write_dict(cfg: Config, locale: str, data: Any, backup: bool = True) -> None:
    path = cfg.dict_path(locale)
    if backup and path.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak = path.with_name(f"{path.name}.bak.{stamp}")
        shutil.copy2(path, bak)
        logger.info("   💾 Backed up %s -> %s", path.name, bak.name)
    if cfg.dict_format == "json":
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        json.loads(text)  # re-parse before replacing the good file
    else:
        text = serialize_ts(locale, data)
        if parse_ts_object(text, locale) != data:
            raise RuntimeError(f"serialized '{locale}' dictionary did not round-trip; refusing to write")
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    atomic_write_text(path, text, mode=mode)


TS_STRING_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "`": "`"}


def ts_export_name(locale: str) -> str:
    """Locale codes may contain '-' (pt-BR) — invalid as a TS identifier."""
    name = re.sub(r"[^A-Za-z0-9_$]", "", locale)
    return name if name and not name[0].isdigit() else "_" + name


def parse_ts_object(content: str, locale: str) -> Any:
    pattern = rf"export\s+const\s+{re.escape(ts_export_name(locale))}(?:\s*:[^=]+?)?\s*=\s*\{{"
    m = re.search(pattern, content)
    if not m:
        raise ValueError(f"no 'export const {ts_export_name(locale)}' object found")
    value, _ = _ts_value(content, m.end() - 1)
    return value


def _skip_ws_comments(content: str, i: int) -> int:
    n = len(content)
    while i < n:
        if content[i] in " \t\n\r":
            i += 1
        elif content[i : i + 2] == "//":
            while i < n and content[i] != "\n":
                i += 1
        elif content[i : i + 2] == "/*":
            i += 2
            while i < n - 1 and content[i : i + 2] != "*/":
                i += 1
            i += 2
        else:
            break
    return i


def _ts_value(content: str, start: int) -> tuple[Any, int]:
    """Parse one value; returns (value, index just after the value)."""
    i = _skip_ws_comments(content, start)
    ch = content[i]
    if ch == "{":
        value, end = _ts_object(content, i)
        return value, end + 1
    if ch == "[":
        value, end = _ts_array(content, i)
        return value, end + 1
    if ch in ('"', "'", "`"):
        value, end = _ts_string(content, i)
        return value, end + 1
    m = re.match(r"[^,}\]\n]+", content[i:])
    literal = m.group(0).strip()
    if literal in ("true", "false"):
        return literal == "true", i + len(literal)
    try:
        return (int(literal) if re.fullmatch(r"-?\d+", literal) else float(literal)), i + len(literal)
    except ValueError:
        return literal, i + len(literal)


def _ts_object(content: str, start: int) -> tuple[dict, int]:
    result: dict[str, Any] = {}
    i = start + 1
    n = len(content)
    while True:
        i = _skip_ws_comments(content, i)
        if i >= n or content[i] == "}":
            return result, i
        key_m = re.match(r'(?:"((?:\\.|[^"])*)"|\'((?:\\.|[^\'])*)\'|(\w+))\s*:', content[i:])
        if not key_m:
            i += 1
            continue
        if key_m.group(1) is not None:
            key, _ = _ts_string('"' + key_m.group(1) + '"', 0)
        elif key_m.group(2) is not None:
            key, _ = _ts_string("'" + key_m.group(2) + "'", 0)
        else:
            key = key_m.group(3)
        i = _skip_ws_comments(content, i + key_m.end())
        value, i = _ts_value(content, i)
        result[key] = value
        i = _skip_ws_comments(content, i)
        if i < n and content[i] == ",":
            i += 1


def _ts_array(content: str, start: int) -> tuple[list, int]:
    result: list[Any] = []
    i = start + 1
    n = len(content)
    while True:
        i = _skip_ws_comments(content, i)
        if i >= n:
            return result, i
        if content[i] == "]":
            return result, i
        value, i = _ts_value(content, i)
        result.append(value)
        i = _skip_ws_comments(content, i)
        if i < n and content[i] == ",":
            i += 1


def _ts_string(content: str, start: int) -> tuple[str, int]:
    quote = content[start]
    i = start + 1
    n = len(content)
    out: list[str] = []
    while i < n:
        ch = content[i]
        if ch == "\\" and i + 1 < n:
            nxt = content[i + 1]
            if nxt == "u" and content[i + 2 : i + 3] == "{":
                close = content.find("}", i + 3)
                if close != -1:
                    try:
                        out.append(chr(int(content[i + 3 : close], 16)))
                        i = close + 1
                        continue
                    except ValueError:
                        pass
            if nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", content[i + 2 : i + 6]):
                out.append(chr(int(content[i + 2 : i + 6], 16)))
                i += 6
                continue
            if nxt == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", content[i + 2 : i + 4]):
                out.append(chr(int(content[i + 2 : i + 4], 16)))
                i += 4
                continue
            out.append(TS_STRING_ESCAPES.get(nxt, nxt))
            i += 2
            continue
        if ch == quote:
            return "".join(out), i
        out.append(ch)
        i += 1
    return "".join(out), i


def ts_escape_string(value: str) -> str:
    """Escape CR/LF, U+2028/U+2029, NUL and C0/C1 so a .ts dictionary parses."""
    out: list[str] = []
    for ch in str(value):
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif code == 0x2028:
            out.append("\\u2028")
        elif code == 0x2029:
            out.append("\\u2029")
        elif code < 0x20 or 0x7F <= code <= 0x9F:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


def ts_key(key: str) -> str:
    return f'"{ts_escape_string(str(key))}"'


def ts_serialize_value(value: Any, indent: int) -> str:
    pad = "  " * indent
    inner = "  " * (indent + 1)
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines = ["{"]
        for k, v in value.items():
            lines.append(f"{inner}{ts_key(str(k))}: {ts_serialize_value(v, indent + 1)},")
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    if isinstance(value, list):
        if not value:
            return "[]"
        lines = ["["]
        for item in value:
            lines.append(f"{inner}{ts_serialize_value(item, indent + 1)},")
        lines.append(f"{pad}]")
        return "\n".join(lines)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return f'"{ts_escape_string(str(value))}"'


def serialize_ts(locale: str, data: Any) -> str:
    name = ts_export_name(locale)
    lines = ['import type { Dictionary } from "./en";', "", f"export const {name}: Dictionary = {{"]
    for key, value in data.items():
        lines.append(f"  {ts_key(str(key))}: {ts_serialize_value(value, 1)},")
    lines += ["};", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Glossary & prompt loading (central family files, repo-local overrides)
# --------------------------------------------------------------------------- #

def load_glossary(cfg: Config, locale: str) -> str:
    """Family glossary files (byte-identical across repos, drift-checked) with
    optional repo-local overrides: ``*.local.json`` merges on top, never the
    other way around."""
    terms: dict[str, str] = {}
    if cfg.prompts_dir:
        for name in (
            "glossary.json",
            "glossary.local.json",
            f"glossary.{locale}.json",
            f"glossary.{locale}.local.json",
        ):
            path = cfg.prompts_dir / name
            if path.is_file():
                try:
                    terms.update(json.loads(path.read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError) as e:
                    logger.warning("Could not read %s: %s", path, e)
    if not terms:
        return "(none)"
    return json.dumps(terms, ensure_ascii=False, indent=2)


def load_instructions(cfg: Config, locale: str) -> str:
    """global.md → local.md → <locale>.md → <locale>.local.md (later wins)."""
    parts: list[str] = []
    if cfg.prompts_dir:
        for name in ("global.md", "local.md", f"{locale}.md", f"{locale}.local.md"):
            path = cfg.prompts_dir / "instructions" / name
            if path.is_file():
                parts.append(path.read_text(encoding="utf-8").strip())
    return "\n\n".join(parts) or "(none)"


def load_prompt(cfg: Config, name: str, kind: str) -> str:
    if cfg.prompts_dir:
        path = cfg.prompts_dir / name
        if path.is_file():
            return path.read_text(encoding="utf-8")
        sys.exit(
            f"Error: {kind} prompt not found at {path}.\n"
            f"Copy the shared prompts/ tree into the repo's translations directory."
        )
    sys.exit(f"Error: [prompts].dir not set in translations.toml — required for --{kind}")


# --------------------------------------------------------------------------- #
# CLDR comparison helpers
# --------------------------------------------------------------------------- #

def plural_family_bases(source_flat: dict[str, str]) -> set[str]:
    """A family exists only when the source has BOTH <base>_one and <base>_other.

    This excludes literal keys such as ``tip_two``, ``select_two`` and
    ``contacts_other``.
    """
    bases: set[str] = set()
    for key in source_flat:
        if key.endswith("_one"):
            base = key[: -len("_one")]
            if f"{base}_other" in source_flat:
                bases.add(base)
    return bases


def _family_suffix(key: str, bases: set[str]) -> tuple[str, str] | None:
    for base in bases:
        prefix = base + "_"
        if key.startswith(prefix):
            suffix = key[len(prefix):]
            if suffix in PLURAL_SUFFIXES:
                return base, suffix
    return None


def compare(
    source_flat: dict[str, str],
    locale_flat: dict[str, str],
    locale: str,
) -> tuple[dict[str, str], list[str], list[dict[str, Any]]]:
    """CLDR-complete comparison.

    Returns ``(missing, expected_target_only, derived)``.

    - ``missing``: source keys (including required source-present plural
      categories) absent/empty in the target.
    - ``expected_target_only``: target-only categories the locale selects
      (e.g. the ``es`` ``_many`` backfill). Never ``extra``.
    - ``derived``: ``{base, category, example_count, base_source}`` for every
      required target category the source does not have. ``base_source`` uses
      the current translated ``_other`` when present, else the source
      ``_other``, else ``_one`` — so ``--fix`` must call ``compare`` again
      after committing the first pass.
    """
    if locale not in PLURAL_CATEGORIES:
        supported = ", ".join(sorted(PLURAL_CATEGORIES))
        raise ValueError(
            f"unsupported locale for CLDR plural parity: {locale!r}. "
            f"Supported: {supported}. Add the locale to PLURAL_CATEGORIES."
        )
    required = PLURAL_CATEGORIES[locale]
    bases = plural_family_bases(source_flat)
    missing: dict[str, str] = {}
    expected_target_only: list[str] = []
    derived: list[dict[str, Any]] = []
    family_keys: set[str] = set()

    for base in sorted(bases):
        for suffix in PLURAL_SUFFIXES:
            key = f"{base}_{suffix}"
            if key in source_flat:
                family_keys.add(key)
        for category in required:
            key = f"{base}_{category}"
            if key in source_flat:
                if not str(locale_flat.get(key, "")).strip():
                    missing[key] = source_flat[key]
            else:
                base_source = (
                    locale_flat.get(f"{base}_other")
                    or source_flat.get(f"{base}_other")
                    or source_flat.get(f"{base}_one")
                    or ""
                )
                derived.append({
                    "base": base,
                    "category": category,
                    "example_count": PLURAL_EXAMPLES[locale][category],
                    "base_source": base_source,
                })
                if str(locale_flat.get(key, "")).strip():
                    expected_target_only.append(key)

    for key, value in source_flat.items():
        if key in family_keys:
            continue
        if not str(locale_flat.get(key, "")).strip():
            missing[key] = value

    return missing, expected_target_only, derived


def compare_or_exit(
    source_flat: dict[str, str],
    locale_flat: dict[str, str],
    locale: str,
) -> tuple[dict[str, str], list[str], list[dict[str, Any]]]:
    try:
        return compare(source_flat, locale_flat, locale)
    except ValueError as exc:
        sys.exit(f"Error: {exc}")


def plural_warnings(
    source_flat: dict[str, str],
    locale_flat: dict[str, str],
    locale: str,
) -> list[str]:
    """Target plural categories the locale never selects (warn, don't fail)."""
    required = set(PLURAL_CATEGORIES[locale])
    bases = plural_family_bases(source_flat)
    warnings: list[str] = []
    for key in locale_flat:
        found = _family_suffix(key, bases)
        if found and found[1] not in required:
            warnings.append(key)
    return warnings


def extra_keys(
    source_flat: dict[str, str],
    locale_flat: dict[str, str],
    locale: str,
) -> list[str]:
    """Target-only keys that are genuinely extra (plural family keys excluded)."""
    bases = plural_family_bases(source_flat)
    out: list[str] = []
    for key in locale_flat:
        if key in source_flat:
            continue
        if _family_suffix(key, bases):
            continue
        out.append(key)
    return out


def plural_note(
    cfg: Config,
    locale: str,
    keys: Iterable[str],
    source_flat: dict[str, str],
) -> str:
    bases = plural_family_bases(source_flat)
    present: dict[str, list[str]] = {}
    for key in keys:
        found = _family_suffix(key, bases)
        if found:
            present.setdefault(found[0], [])
            if found[1] not in present[found[0]]:
                present[found[0]].append(found[1])
    if not present:
        return "(no plural families in this batch)"
    if locale not in PLURAL_EXAMPLES:
        return f"(plural guidance unavailable for unknown locale {locale!r})"
    lines = [
        "Plural families in this batch — produce the wording for each key's own category:",
    ]
    for base in sorted(present):
        detail = ", ".join(
            f"`{cat}` (example {PLURAL_EXAMPLES[locale][cat]:g})"
            for cat in PLURAL_CATEGORIES[locale]
        )
        lines.append(f"- `{base}` → {detail}")
    lines.append(
        "Never copy the English `_other` sentence into `_many`/`_few`; never add a "
        "category the target language does not select; a category the source does not "
        "have is derived from the base/`_other` wording, not copied literally."
    )
    if locale in ("fr", "pt-BR"):
        lines.append("Fractions such as 1.5 select `one` in this locale, not `other`.")
    if locale == "pl":
        lines.append("`other` is the fractional category (e.g. 1.5); 2–4 select `few`.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# LLM client (OpenAI-compatible, stdlib urllib)
# --------------------------------------------------------------------------- #

def effective_port(scheme: str, port: int | None) -> int | None:
    if port is not None:
        return port
    return {"https": 443, "http": 80}.get(scheme)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse cross-origin, port-change or scheme-downgrade redirects (the
    bearer key must not follow one)."""

    def __init__(self, scheme: str, host: str, port: int | None):
        self.scheme = scheme
        self.host = host
        self.port = port

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if (
            parts.scheme != self.scheme
            or parts.hostname != self.host
            or effective_port(parts.scheme, parts.port)
            != effective_port(self.scheme, self.port)
        ):
            raise RuntimeError(f"refusing cross-origin/downgrade redirect to {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validate_base_url(raw: str, allow_localhost_http: bool) -> str:
    url = (raw or "").rstrip("/")
    parts = urllib.parse.urlsplit(url)
    localhost = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme == "https":
        return url
    if parts.scheme == "http" and allow_localhost_http and localhost:
        return url
    sys.exit(
        "Error: TRANSLATION_BASE_URL must use https:// "
        "(plain http is allowed only for localhost with --allow-localhost-http)."
    )


def adapt_request(
    detail: str,
    send_temperature: bool,
    max_tokens_param: str | None,
) -> tuple[bool, str | None, bool]:
    """Pure 400 adaptation helper: return (send_temperature, param, changed)."""
    changed = False
    if "temperature" in detail and send_temperature:
        send_temperature = False
        changed = True
    if "max_completion_tokens" in detail:
        if max_tokens_param != "max_completion_tokens":
            max_tokens_param = "max_completion_tokens"
            changed = True
    elif "max_tokens" in detail and max_tokens_param != "max_completion_tokens":
        if max_tokens_param == "max_tokens":
            max_tokens_param = "max_completion_tokens"
            changed = True
        elif max_tokens_param in (None, "auto", ""):
            max_tokens_param = "max_completion_tokens"
            changed = True
    return send_temperature, max_tokens_param, changed


def scrub_error_detail(detail: str, secret: str | None = None) -> str:
    """Keep the status's first line but never echo the configured key or a
    Bearer/sk-shaped token into an exception, log or packet."""
    text = detail or ""
    if secret:
        text = text.replace(secret, "[redacted]")
    text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{6,}\b", "sk-[redacted]", text)
    first = text.splitlines()[0].strip() if text.splitlines() else ""
    return first[:300]


def backoff_delay(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return min(60.0, max(0.0, float(retry_after)))
        except ValueError:
            pass
    base = min(30.0, 2.0 ** (attempt + 1))
    return base + random.uniform(0, min(1.0, base * 0.25))


class LLM:
    def __init__(self, cfg: Config, mode: str = "fix", allow_localhost_http: bool | None = None):
        self.api_key = env("TRANSLATION_API_KEY")
        allow_localhost_http = (
            env_bool("TRANSLATION_ALLOW_LOCALHOST_HTTP", False)
            if allow_localhost_http is None
            else allow_localhost_http
        )
        self.base_url = validate_base_url(
            env("TRANSLATION_BASE_URL", "https://api.openai.com/v1") or "",
            bool(allow_localhost_http),
        )
        self.model = env("TRANSLATION_MODEL")
        self.max_tokens = int(env_number("TRANSLATION_MAX_TOKENS", cfg.max_tokens))
        self.max_tokens_param = env("TRANSLATION_MAX_TOKENS_PARAM", cfg.max_tokens_param)
        self.timeout = int(env_number("TRANSLATION_TIMEOUT", cfg.timeout))
        self.retries = int(env_number("TRANSLATION_RETRIES", cfg.retries))
        self.max_response_bytes = int(
            env_number("TRANSLATION_MAX_RESPONSE_BYTES", cfg.max_response_bytes)
        )
        if not self.api_key or not self.model:
            sys.exit(
                "Error: --fix/--review require TRANSLATION_API_KEY and TRANSLATION_MODEL (env or .env).\n"
                "Run: python3 scripts/translations/check_translations.py --init-env   "
                "# create/append the .env template, then fill in the values"
            )
        # Explicit empty TRANSLATION_TEMPERATURE suppresses it (never fall back
        # to 0.3 for a model that rejects the parameter).
        explicit_temp = os.environ.get("TRANSLATION_TEMPERATURE")
        send_temp_env = env_bool("TRANSLATION_SEND_TEMPERATURE")
        if send_temp_env is not None:
            self.send_temperature = send_temp_env
        elif explicit_temp is not None and explicit_temp.strip() == "":
            self.send_temperature = False
        else:
            self.send_temperature = not re.match(r"^(gpt-[5-9]|o\d)", self.model, re.I)
        self.temperature = env_number("TRANSLATION_TEMPERATURE", cfg.temperature)
        if self.max_tokens_param is None:
            self.max_tokens_param = (
                "max_completion_tokens"
                if re.match(r"^(gpt-[5-9]|o\d)", self.model, re.I)
                else "max_tokens"
            )
        reasoning = (
            env(f"TRANSLATION_REASONING_{mode.upper()}")
            or env("TRANSLATION_REASONING")
        )
        if reasoning and reasoning not in VALID_REASONING:
            sys.exit(
                f"Error: TRANSLATION_REASONING_{mode.upper()} must be one of "
                f"{', '.join(VALID_REASONING)} (got '{reasoning}')"
            )
        self.reasoning = reasoning
        self._adapted_temperature = False
        self._adapted_tokens = False
        parts = urllib.parse.urlsplit(self.base_url)
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port
        self.opener = urllib.request.build_opener(
            SafeRedirectHandler(self._scheme, self._host, self._port)
        )

    def body(self, prompt: str) -> dict:
        body: dict[str, Any] = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}],
        }
        if self.send_temperature:
            body["temperature"] = self.temperature
        if self.max_tokens_param != "none":
            body[self.max_tokens_param] = self.max_tokens
        if self.reasoning:
            body["reasoning_effort"] = self.reasoning
        return body

    RETRYABLE_HTTP = {429, 500, 502, 503, 504}

    def _request(self, req: urllib.request.Request) -> dict:
        with self.opener.open(req, timeout=self.timeout) as res:
            if self._scheme == "https" and res.geturl().split(":", 1)[0] != "https":
                raise RuntimeError("refusing a downgraded response URL")
            content_type = (res.headers.get("Content-Type") or "").lower()
            if "json" not in content_type:
                raise RuntimeError(f"unexpected Content-Type: {content_type or 'missing'}")
            raw = res.read(self.max_response_bytes + 1)
            if len(raw) > self.max_response_bytes:
                raise RuntimeError(
                    f"response exceeds TRANSLATION_MAX_RESPONSE_BYTES ({self.max_response_bytes})"
                )
            return json.loads(raw.decode("utf-8"))

    def _adapt_400(self, detail: str) -> bool:
        send_temp, param, changed = adapt_request(
            detail, self.send_temperature, self.max_tokens_param
        )
        if send_temp != self.send_temperature and not self._adapted_temperature:
            self.send_temperature = send_temp
            self._adapted_temperature = True
            changed = True
        if param != self.max_tokens_param and not self._adapted_tokens:
            self.max_tokens_param = param
            self._adapted_tokens = True
            changed = True
        return changed

    def complete(self, prompt: str) -> tuple[str, dict, str]:
        """POST one chat completion; return (content, usage, finish_reason)."""
        last: Exception | None = None
        attempt = 0
        adapt_left = 2  # one temperature correction + one token-parameter correction
        while attempt <= self.retries:
            body = json.dumps(self.body(prompt)).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
            )
            retry_after: str | None = None
            try:
                payload = self._request(req)
                choice = (payload.get("choices") or [{}])[0]
                content = (choice.get("message") or {}).get("content", "") or ""
                usage = payload.get("usage") or {}
                finish = choice.get("finish_reason") or ""
                return content.strip(), usage, finish
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:4000]
                if exc.code == 400 and adapt_left > 0 and self._adapt_400(detail):
                    adapt_left -= 1
                    logger.warning(
                        "   ⚠️  model rejected a parameter; retrying with the corrected payload"
                    )
                    continue
                if exc.code in self.RETRYABLE_HTTP and attempt < self.retries:
                    last = RuntimeError(f"HTTP {exc.code}")
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                else:
                    safe_detail = scrub_error_detail(detail, self.api_key)
                    raise RuntimeError(
                        f"LLM request failed ({exc.code}): {safe_detail}"
                    ) from exc
            except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as exc:
                if attempt < self.retries:
                    last = exc
                else:
                    raise RuntimeError(f"LLM request failed: {exc}") from exc
            if attempt < self.retries:
                delay = backoff_delay(attempt, retry_after)
                logger.warning(
                    "   ⚠️  attempt %d/%d failed (%s) — retrying in %.1fs",
                    attempt + 1, self.retries + 1, last, delay,
                )
                time.sleep(delay)
            attempt += 1
        raise RuntimeError(f"LLM request failed after {self.retries + 1} attempts: {last}")

    def list_models(self) -> list[str]:
        req = urllib.request.Request(
            f"{self.base_url}/models",
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        payload = self._request(req)
        return [item.get("id", "") for item in payload.get("data", []) if item.get("id")]


def parse_json_response(content: str) -> Any:
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start == -1:
            raise
        return json.JSONDecoder().raw_decode(text[start:])[0]


def render_prompt(
    template: str,
    cfg: Config,
    locale: str,
    items: Any,
    source_flat: dict[str, str] | None = None,
    nonce: str | None = None,
) -> str:
    if source_flat is None:
        source_flat = {k: v for k, v in items.items() if isinstance(v, str)}
    nonce = nonce or secrets.token_hex(8)
    data_block = (
        f"<<<BEGIN-TRANSLATION-DATA {nonce}>>>\n"
        f"{json.dumps(items, ensure_ascii=False, indent=2)}\n"
        f"<<<END-TRANSLATION-DATA {nonce}>>>"
    )
    return (
        template
        .replace("{{project}}", cfg.project)
        .replace("{{source_locale}}", cfg.source)
        .replace("{{target_locale}}", locale)
        .replace("{{target_name}}", cfg.name_of(locale))
        .replace("{{glossary}}", load_glossary(cfg, locale))
        .replace("{{instructions}}", load_instructions(cfg, locale))
        .replace("{{plural_note}}", plural_note(cfg, locale, list(items), source_flat))
        .replace("{{items}}", data_block)
    )


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #

def tags_of(s: str) -> str:
    return "".join(sorted(re.findall(r"<[^>]+>", s)))


PLACEHOLDER_RE = re.compile(r"\{\{[^{}]*\}\}|\{[^{}]+\}")


def placeholders_of(s: str) -> str:
    """Canonical form of every placeholder ({{i18next}} and {single} styles)."""
    return "".join(sorted(PLACEHOLDER_RE.findall(s)))


def guard_translation(key: str, source: str, candidate: Any) -> str | None:
    """Return the cleaned candidate, or None when it must be rejected."""
    if not isinstance(candidate, str):
        logger.warning("   ⚠️  %s: non-string response — skipped", key)
        return None
    candidate = candidate.strip()
    if not candidate:
        logger.warning("   ⚠️  %s: empty translation — skipped", key)
        return None
    if tags_of(source) != tags_of(candidate):
        logger.warning("   ⚠️  %s: inline markup would change — skipped", key)
        return None
    if placeholders_of(source) != placeholders_of(candidate):
        logger.warning("   ⚠️  %s: placeholders would change (%s → %s) — skipped",
                       key, placeholders_of(source) or "none", placeholders_of(candidate) or "none")
        return None
    # A URL followed by CJK/full-width punctuation must compare equal to the
    # source URL; otherwise a correct translation reads as "adds a URL".
    def _urls(text: str) -> set[str]:
        return {u.rstrip(".,;:!?)]}>，。、；：！？）】》”’") for u in URL_RE.findall(text)}

    added_urls = _urls(candidate) - _urls(source)
    added_schemes = (
        set(UNSAFE_SCHEME_RE.findall(candidate))
        - set(UNSAFE_SCHEME_RE.findall(source))
    )
    added_relative = (
        set(SCHEME_RELATIVE_RE.findall(candidate))
        - set(SCHEME_RELATIVE_RE.findall(source))
    )
    if added_urls or added_schemes or added_relative:
        logger.warning("   ⚠️  %s: translation adds a URL/unsafe scheme — skipped", key)
        return None
    added_emails = set(EMAIL_RE.findall(candidate)) - set(EMAIL_RE.findall(source))
    if added_emails:
        logger.warning("   ⚠️  %s: translation adds an email — skipped", key)
        return None
    if BIDI_RE.search(candidate) or ZERO_WIDTH_RE.search(candidate):
        logger.warning("   ⚠️  %s: translation contains bidi/zero-width controls — skipped", key)
        return None
    if CONTROL_RE.search(candidate):
        logger.warning("   ⚠️  %s: translation contains control characters — skipped", key)
        return None
    if len(candidate) > max(MAX_LENGTH_ABS, int(MAX_LENGTH_FACTOR * len(source))):
        logger.warning("   ⚠️  %s: translation exceeds the length budget — skipped", key)
        return None
    return candidate


# --------------------------------------------------------------------------- #
# Checkpoint / resume
# --------------------------------------------------------------------------- #

def source_hash(source_flat: dict[str, str]) -> str:
    payload = json.dumps(
        {k: source_flat[k] for k in sorted(source_flat)},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def prompt_hash(template: str, cfg: Config, locale: str) -> str:
    digest = hashlib.sha256()
    digest.update(template.encode("utf-8"))
    digest.update(load_instructions(cfg, locale).encode("utf-8"))
    digest.update(load_glossary(cfg, locale).encode("utf-8"))
    digest.update(locale.encode("utf-8"))
    return digest.hexdigest()


@contextlib.contextmanager
def state_lock(path: Path, timeout: float = 10.0, stale: float = 3600.0):
    """Portable O_CREAT|O_EXCL lockfile with stale expiry (no fcntl)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    body = f"{os.getpid()} {time.time():.3f}\n"
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, body.encode("utf-8"))
            finally:
                os.close(fd)
            break
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except FileNotFoundError:
                continue
            if age > stale:
                try:
                    lock.unlink()
                except FileNotFoundError:
                    pass
                continue
            if time.time() > deadline:
                raise RuntimeError(f"timed out waiting for checkpoint lock {lock}")
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            lock.unlink()
        except FileNotFoundError:
            pass


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def locale_lock_path(cfg: Config, locale: str) -> Path:
    """One lock target per locale, shared by checkpoint and dictionary writes."""
    return cfg.root / ".translations-state" / locale


def apply_translation_updates(cfg: Config, locale: str, updates: dict[str, Any]) -> Any:
    """Read-modify-write one dictionary under the per-locale lock.

    The read happens inside the lock so a concurrent process cannot lose
    another writer's keys; ``write_dict`` then backs up, re-parses and fsyncs.
    """
    with state_lock(locale_lock_path(cfg, locale)):
        current = read_nested(cfg, locale)
        merged = overlay_translations(current, updates)
        write_dict(cfg, locale, merged)
        return merged


class Checkpoint:
    """Per-locale checkpoint in ``<repo>/.translations-state/<locale>.json``.

    Keyed by template version + prompt hash + source hash + locale. Written
    only when applying; removed on a completed apply. A key mismatch discards
    the file with a message.
    """

    def __init__(
        self,
        cfg: Config,
        locale: str,
        prompt_digest: str,
        source_digest: str,
        enabled: bool,
    ):
        self.enabled = enabled
        self.path = cfg.root / ".translations-state" / f"{locale}.json"
        self.lock_path = locale_lock_path(cfg, locale)
        self.meta = {
            "template_version": TEMPLATE_VERSION,
            "prompt_hash": prompt_digest,
            "source_hash": source_digest,
            "locale": locale,
        }
        payload = json.dumps(self.meta, sort_keys=True).encode("utf-8")
        self.state_key = hashlib.sha256(payload).hexdigest()

    def _mismatch_reason(self, meta: dict) -> str:
        if meta.get("template_version") and meta.get("template_version") != TEMPLATE_VERSION:
            return f"template version {meta.get('template_version')} != {TEMPLATE_VERSION}"
        return "prompt/source hash changed"

    def load(self) -> dict[str, str]:
        if not self.enabled or not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("   ⚠️  ignoring unreadable checkpoint %s: %s", self.path, exc)
            return {}
        meta = data.get("meta") or {}
        if data.get("state_key") != self.state_key:
            print(f"   ⚠️  discarding checkpoint {self.path.name}: {self._mismatch_reason(meta)}")
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            return {}
        return data.get("translations") or {}

    def update(self, translations: dict[str, str]) -> None:
        if not self.enabled or not translations:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with state_lock(self.lock_path):
            current: dict[str, str] = {}
            if self.path.is_file():
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    data = {}
                if data.get("state_key") != self.state_key:
                    print(
                        f"   ⚠️  discarding checkpoint {self.path.name} under lock: "
                        f"{self._mismatch_reason(data.get('meta') or {})}"
                    )
                else:
                    current = data.get("translations") or {}
            current.update(translations)
            atomic_write_json(
                self.path,
                {"state_key": self.state_key, "meta": self.meta, "translations": current},
            )

    def clear(self) -> None:
        if not self.enabled or not self.path.exists():
            return
        with state_lock(self.lock_path):
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        try:
            self.path.parent.rmdir()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Batching (key count + characters) and bounded submission
# --------------------------------------------------------------------------- #

def inflight_limit(workers: int) -> int:
    return max(1, 2 * max(1, int(workers)))


def make_batches(
    units: list[list[str]],
    size_of: Callable[[str], int],
    batch_size: int,
    batch_max_chars: int,
) -> list[list[str]]:
    """Combine atomic units into batches without splitting a unit (a family)."""
    batches: list[list[str]] = []
    current: list[str] = []
    chars = 0
    for unit in units:
        unit_chars = sum(size_of(key) for key in unit)
        if current and (
            len(current) + len(unit) > batch_size
            or chars + unit_chars > batch_max_chars
        ):
            batches.append(current)
            current = []
            chars = 0
        current.extend(unit)
        chars += unit_chars
    if current:
        batches.append(current)
    return batches


def iter_bounded(
    pool: ThreadPoolExecutor,
    func: Callable[[list[str]], Any],
    batches: list[list[str]],
    max_inflight: int,
) -> Iterator[tuple[list[str], Any]]:
    """Yield (batch, future) while keeping at most ``max_inflight`` submitted."""
    iterator = iter(batches)
    inflight: dict[Any, list[str]] = {}

    def submit_next() -> bool:
        try:
            batch = next(iterator)
        except StopIteration:
            return False
        inflight[pool.submit(func, batch)] = batch
        return True

    for _ in range(max_inflight):
        if not submit_next():
            break
    while inflight:
        done, _ = wait(list(inflight), return_when=FIRST_COMPLETED)
        for future in done:
            batch = inflight.pop(future)
            yield batch, future
            submit_next()


class BatchLengthError(RuntimeError):
    def __init__(self, keys: list[str], requests: int):
        self.keys = keys
        super().__init__(
            f"finish_reason=length for {len(keys)} key(s) after {requests} request(s)"
        )


def bisect_budget(n: int) -> int:
    return 2 * math.ceil(math.log2(max(n, 1))) + 3


def _translate_chunk_into(
    llm: LLM,
    template: str,
    cfg: Config,
    locale: str,
    chunk: list[str],
    source_map: dict[str, str],
    source_flat: dict[str, str],
    stats: dict[str, int],
    budget: dict[str, Any],
    out: dict[str, str],
    failed: set[str],
    state: dict[str, str | None],
) -> None:
    if budget["left"] <= 0:
        failed.update(chunk)
        if state["kind"] is None:
            state["kind"] = budget.get("last_kind") or "budget"
        return
    budget["left"] -= 1
    budget["used"] += 1
    prompt = render_prompt(
        template, cfg, locale, {k: source_map[k] for k in chunk}, source_flat
    )
    try:
        content, usage, finish = llm.complete(prompt)
    except Exception as exc:
        failed.update(chunk)
        if state["kind"] is None:
            state["kind"] = f"error: {exc}"
        return
    stats["prompt"] += int(usage.get("prompt_tokens", 0) or 0)
    stats["completion"] += int(usage.get("completion_tokens", 0) or 0)
    details = usage.get("completion_tokens_details") or {}
    stats["reasoning"] += int(details.get("reasoning_tokens", 0) or 0)
    if finish == "length":
        budget["last_kind"] = "length"
        state["kind"] = "length"
        if len(chunk) == 1:
            failed.add(chunk[0])
            return
        mid = len(chunk) // 2
        _translate_chunk_into(
            llm, template, cfg, locale, chunk[:mid], source_map, source_flat,
            stats, budget, out, failed, state,
        )
        _translate_chunk_into(
            llm, template, cfg, locale, chunk[mid:], source_map, source_flat,
            stats, budget, out, failed, state,
        )
        return
    try:
        parsed = parse_json_response(content)
    except json.JSONDecodeError:
        budget["last_kind"] = "parse"
        if state["kind"] is None:
            state["kind"] = "parse"
        if len(chunk) == 1:
            failed.add(chunk[0])
            return
        mid = len(chunk) // 2
        _translate_chunk_into(
            llm, template, cfg, locale, chunk[:mid], source_map, source_flat,
            stats, budget, out, failed, state,
        )
        _translate_chunk_into(
            llm, template, cfg, locale, chunk[mid:], source_map, source_flat,
            stats, budget, out, failed, state,
        )
        return
    if not isinstance(parsed, dict):
        budget["last_kind"] = "parse"
        if state["kind"] is None:
            state["kind"] = "parse"
        if len(chunk) == 1:
            failed.add(chunk[0])
            return
        mid = len(chunk) // 2
        _translate_chunk_into(
            llm, template, cfg, locale, chunk[:mid], source_map, source_flat,
            stats, budget, out, failed, state,
        )
        _translate_chunk_into(
            llm, template, cfg, locale, chunk[mid:], source_map, source_flat,
            stats, budget, out, failed, state,
        )
        return
    for key in chunk:
        guarded = guard_translation(key, source_map[key], parsed.get(key))
        if guarded is not None:
            out[key] = guarded
        else:
            failed.add(key)


def translate_chunk(
    llm: LLM,
    template: str,
    cfg: Config,
    locale: str,
    chunk: list[str],
    source_map: dict[str, str],
    source_flat: dict[str, str],
    stats: dict[str, int],
    budget: dict[str, Any],
) -> tuple[dict[str, str], set[str], str | None]:
    """Translate one chunk, bisecting on length/parse failure within a budget.

    Returns ``(translations, failed_keys, kind)``. A failing branch never
    discards its sibling: partial translations survive and only the truly
    failed keys are reported. ``kind`` is ``length`` (a real finish_reason),
    ``parse`` (invalid/oversized-shape JSON), ``budget`` (bisect exhausted with
    no classified failure), or ``error: ...`` (transport).
    """
    out: dict[str, str] = {}
    failed: set[str] = set()
    state: dict[str, str | None] = {"kind": None}
    _translate_chunk_into(
        llm, template, cfg, locale, chunk, source_map, source_flat,
        stats, budget, out, failed, state,
    )
    return out, failed, state["kind"]


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def target_locales(cfg: Config, only: str | None) -> list[str]:
    locales = cfg.locales
    if locales is None:
        locales = sorted(
            p.stem for p in cfg.dict_dir.glob("*.ts")
            if not p.stem.startswith(".") and not p.stem.endswith(".pending")
        ) if cfg.dict_format == "ts" else sorted(
            p.stem for p in cfg.dict_dir.glob("*.json")
            if not p.stem.startswith(".") and not p.stem.endswith(".pending")
        )
    locales = [l for l in locales if l != cfg.source]
    if only:
        locales = [only]
    return locales


def run_check(cfg: Config, llm: LLM | None, locales: list[str], args) -> int:
    source_flat = read_dict(cfg, cfg.source)
    exit_code = EXIT_OK
    total_missing = 0

    for locale in locales:
        path = cfg.dict_path(locale)
        if not path.is_file():
            print(f"❌ {locale}: dictionary missing ({path.name})")
            exit_code = EXIT_USAGE
            continue
        locale_flat = read_dict(cfg, locale)
        missing, expected_target_only, derived = compare_or_exit(source_flat, locale_flat, locale)
        derived_missing = [
            d for d in derived
            if not str(locale_flat.get(f"{d['base']}_{d['category']}", "")).strip()
        ]
        extra = extra_keys(source_flat, locale_flat, locale)
        warnings = plural_warnings(source_flat, locale_flat, locale)
        if not missing and not derived_missing and not extra:
            note = ""
            if warnings:
                note = f" — {len(warnings)} unused plural categor{'y' if len(warnings) == 1 else 'ies'}: {', '.join(warnings)}"
            print(f"✅ {locale}: complete ({len(locale_flat)} keys){note}")
            continue
        if missing:
            total_missing += len(missing)
            print(f"❌ {locale}: {len(missing)} missing/empty key(s):")
            for k in missing:
                print(f"   • {k}")
        if derived_missing:
            total_missing += len(derived_missing)
            print(f"❌ {locale}: {len(derived_missing)} missing required plural categor"
                  f"{'y' if len(derived_missing) == 1 else 'ies'}:")
            for d in derived_missing:
                print(
                    f"   • {d['base']}_{d['category']} (family '{d['base']}', "
                    f"example {d['example_count']:g})"
                )
        if extra:
            level = "❌" if cfg.fail_on_extra else "⚠️ "
            print(f"{level} {locale}: {len(extra)} extra key(s) not in {cfg.source}:")
            for k in extra:
                print(f"   • {k}")
            if cfg.fail_on_extra:
                exit_code = EXIT_USAGE
        for warning in warnings:
            print(f"   ⚠️  {locale}: plural category never selected here: {warning}")

    for locale in locales:
        if not cfg.dict_path(locale).is_file():
            print(f"⚠️  locale '{locale}' has no dictionary file")
    if total_missing:
        if not args.fix and not args.review:
            print("\nRun with --fix to auto-generate translations.")
        return EXIT_USAGE
    if exit_code != EXIT_OK:
        return exit_code
    print("\n✅ All translations are complete!")
    return EXIT_OK


def _review_units(
    cfg: Config,
    source_flat: dict[str, str],
    locale_flat: dict[str, str],
) -> list[list[str]]:
    """Atomic units: one unit per detected plural family, one key otherwise."""
    bases = plural_family_bases(source_flat)
    handled: set[str] = set()
    units: list[list[str]] = []
    for base in sorted(bases):
        keys = [
            key for key in locale_flat
            if _family_suffix(key, {base}) is not None
        ]
        if keys:
            units.append(sorted(keys))
            handled.update(keys)
    for key, value in source_flat.items():
        if key in handled or key not in locale_flat:
            continue
        if locale_flat.get(key, "").strip():
            units.append([key])
    return units


def _review_items(
    source_flat: dict[str, str],
    locale_flat: dict[str, str],
    keys: list[str],
) -> dict[str, dict[str, str]]:
    bases = plural_family_bases(source_flat)
    items: dict[str, dict[str, str]] = {}
    for key in keys:
        found = _family_suffix(key, bases)
        if found:
            base = found[0]
            source_text = (
                source_flat.get(key)
                or locale_flat.get(f"{base}_other")
                or source_flat.get(f"{base}_other")
                or source_flat.get(f"{base}_one")
                or ""
            )
        else:
            source_text = source_flat.get(key, "")
        items[key] = {"en": source_text, "current": locale_flat[key]}
    return items


def run_fix(cfg: Config, llm: LLM, locales: list[str], args) -> int:
    source_data = read_nested(cfg, cfg.source)
    source_values = flatten_values(source_data)
    source_flat = flatten(source_data)
    template = load_prompt(cfg, "translate.md", "fix")
    batch_size = max(1, int(args.batch_size))
    max_chars = max(1, int(cfg.batch_max_chars))
    had_usage = False
    had_fail = False
    source_digest = source_hash(source_flat)

    for locale in locales:
        if not cfg.dict_path(locale).is_file():
            print(f"❌ {locale}: dictionary missing ({cfg.dict_path(locale).name})")
            had_usage = True
            continue
        try:
            locale_data = read_nested(cfg, locale)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"❌ {locale}: unreadable dictionary: {exc}")
            had_usage = True
            continue
        locale_flat = flatten(locale_data)
        missing, _, _ = compare_or_exit(source_flat, locale_flat, locale)
        missing = {
            k: v for k, v in missing.items() if isinstance(source_values.get(k), str)
        }
        verbatim = {
            k: source_values[k] for k in source_values
            if k not in locale_flat and not isinstance(source_values[k], str)
        }
        if verbatim:
            print(f"   • {locale}: copying {len(verbatim)} non-string leaf(s) verbatim")

        applying = bool(args.apply and not args.dry_run)
        checkpoint = Checkpoint(
            cfg, locale, prompt_hash(template, cfg, locale), source_digest, applying
        )
        translations: dict[str, str] = {}
        restored_count = 0
        initial_missing_count = len(missing)
        started = time.time()
        if applying:
            restored = checkpoint.load()
            if restored:
                restored_count = len(restored)
                translations.update(restored)
                print(f"   ↻ {locale}: resumed {len(restored)} key(s) from checkpoint")
                missing = {k: v for k, v in missing.items() if k not in translations}

        failures = 0
        stats = {"prompt": 0, "completion": 0, "reasoning": 0}
        consecutive_length = 0
        aborted = False

        if missing:
            units = [[key] for key in missing]
            batches = make_batches(
                units, lambda k: len(k) + len(missing[k]), batch_size, max_chars
            )
            print(
                f"🔧 {locale}: translating {len(missing)} key(s) with {llm.model} "
                f"in {len(batches)} batch(es) of ≤{batch_size}…"
            )

            def work(chunk: list[str]) -> tuple[dict[str, str], set[str], str | None]:
                budget = {"left": bisect_budget(len(chunk)), "used": 0}
                return translate_chunk(
                    llm, template, cfg, locale, chunk, missing, source_flat,
                    stats, budget,
                )

            with ThreadPoolExecutor(max_workers=max(1, int(args.concurrency))) as pool:
                for chunk, future in iter_bounded(
                    pool, work, batches, inflight_limit(int(args.concurrency))
                ):
                    try:
                        result, failed_keys, kind = future.result()
                    except Exception as exc:  # defensive: never lose the loop
                        result, failed_keys, kind = {}, set(chunk), f"error: {exc}"
                    if result:
                        translations.update(result)
                        if applying:
                            checkpoint.update(result)
                    if failed_keys:
                        failures += len(failed_keys)
                    if kind == "length":
                        consecutive_length += 1
                        if consecutive_length >= 3:
                            print(
                                f"   ❌ aborting {locale}: 3 consecutive "
                                f"finish_reason=length failures — raise "
                                f"TRANSLATION_MAX_TOKENS (batch starting '{chunk[0]}')"
                            )
                            had_fail = True
                            aborted = True
                            break
                    else:
                        consecutive_length = 0
                        if kind and kind.startswith("error:"):
                            logger.warning(
                                "   ⚠️  %s: batch of %d key(s) failed: %s",
                                locale, len(failed_keys), kind,
                            )
                        elif kind == "parse":
                            logger.warning(
                                "   ⚠️  %s: batch of %d key(s) could not be parsed "
                                "(bisect budget exhausted)",
                                locale, len(failed_keys),
                            )
                        elif kind == "budget":
                            logger.warning(
                                "   ⚠️  %s: batch of %d key(s) failed "
                                "(bisect budget exhausted)",
                                locale, len(failed_keys),
                            )

        if aborted:
            had_fail = True
        else:
            # Step 1 commit: write source-present translations before deriving.
            effective_target = {**locale_flat, **translations}
            if applying and (verbatim or translations):
                locale_data = apply_translation_updates(
                    cfg, locale, {**verbatim, **translations}
                )
                locale_flat = flatten(locale_data)
                effective_target = {**locale_flat, **translations}

            # Step 2: recompute derived from the committed target `_other`.
            _, _, derived = compare_or_exit(source_flat, effective_target, locale)
            derived_todo = [
                d for d in derived
                if not str(effective_target.get(f"{d['base']}_{d['category']}", "")).strip()
            ]

            # Step 3: translate the derived set as one family-complete batch.
            derived_aborted = False
            if derived_todo:
                families: dict[str, list[dict[str, Any]]] = {}
                for entry in derived_todo:
                    families.setdefault(entry["base"], []).append(entry)
                units = [
                    [f"{base}_{entry['category']}" for entry in entries]
                    for base, entries in sorted(families.items())
                ]
                base_source = {
                    f"{entry['base']}_{entry['category']}": entry["base_source"]
                    for entry in derived_todo
                }
                dbatches = make_batches(
                    units, lambda k: len(k) + len(base_source.get(k, "")),
                    batch_size, max_chars,
                )
                print(
                    f"🧩 {locale}: deriving {len(derived_todo)} required plural "
                    f"categor{'y' if len(derived_todo) == 1 else 'ies'} "
                    f"in {len(dbatches)} family batch(es)…"
                )

                def dwork(chunk: list[str]) -> tuple[dict[str, str], set[str], str | None]:
                    budget = {"left": bisect_budget(len(chunk)), "used": 0}
                    return translate_chunk(
                        llm, template, cfg, locale, chunk, base_source,
                        source_flat, stats, budget,
                    )

                derived_translations: dict[str, str] = {}
                derived_consecutive_length = 0
                with ThreadPoolExecutor(max_workers=max(1, int(args.concurrency))) as pool:
                    for chunk, future in iter_bounded(
                        pool, dwork, dbatches, inflight_limit(int(args.concurrency))
                    ):
                        try:
                            result, failed_keys, kind = future.result()
                        except Exception as exc:
                            result, failed_keys, kind = {}, set(chunk), f"error: {exc}"
                        if result:
                            derived_translations.update(result)
                        if failed_keys:
                            failures += len(failed_keys)
                        if kind == "length":
                            derived_consecutive_length += 1
                            if derived_consecutive_length >= 3:
                                print(
                                    f"   ❌ aborting {locale} derived pass: 3 consecutive "
                                    f"finish_reason=length failures — raise "
                                    f"TRANSLATION_MAX_TOKENS (batch starting '{chunk[0]}')"
                                )
                                had_fail = True
                                derived_aborted = True
                                break
                        else:
                            derived_consecutive_length = 0
                            if kind:
                                logger.warning(
                                    "   ⚠️  %s: derived family batch failed (%s): %s",
                                    locale, kind, ", ".join(sorted(failed_keys)) or "-",
                                )
                if applying and derived_translations and not derived_aborted:
                    checkpoint.update(derived_translations)
                    locale_data = apply_translation_updates(
                        cfg, locale, {**translations, **derived_translations}
                    )
                if derived_translations:
                    translations.update(derived_translations)

            if applying and not derived_aborted:
                checkpoint.clear()

        if failures:
            had_fail = True
            print(f"   ⚠️  {failures} key(s) failed or rejected (kept as-is).")
        translated_count = max(0, len(translations) - restored_count)
        skipped_count = max(0, len(source_flat) - initial_missing_count)
        if args.verbose:
            for key in sorted(translations):
                print(f"   • {key}: \"{translations[key][:80]}\"")
        print(
            f"📊 {locale}: {translated_count} translated, {failures} failed, "
            f"{skipped_count} skipped · {time.time() - started:.0f}s · "
            f"↑{stats['prompt']} ↓{stats['completion']} "
            f"reasoning {stats['reasoning']} tok"
        )
        if not applying and translations:
            print("   (dry run — re-run with --apply to write)")

    if had_usage:
        return EXIT_USAGE
    return EXIT_FAILED if had_fail else EXIT_OK


def run_review(cfg: Config, llm: LLM, locales: list[str], args) -> int:
    source_values = flatten_values(read_nested(cfg, cfg.source))
    source_flat = flatten(source_values)
    template = load_prompt(cfg, "review.md", "review")
    batch_size = max(1, int(args.batch_size))
    max_chars = max(1, int(cfg.batch_max_chars))
    had_usage = False
    had_fail = False
    source_digest = source_hash(source_flat)

    for locale in locales:
        if not cfg.dict_path(locale).is_file():
            print(f"❌ {locale}: dictionary missing ({cfg.dict_path(locale).name})")
            had_usage = True
            continue
        locale_data = read_nested(cfg, locale)
        locale_flat = flatten(locale_data)
        missing, _, _ = compare_or_exit(source_flat, locale_flat, locale)
        if missing:
            logger.warning(
                "   ⚠️  %s: %d key(s) missing — reviewing existing keys only (run --fix first)",
                locale, len(missing),
            )
        units = _review_units(cfg, source_flat, locale_flat)
        if not units:
            print(f"✅ {locale}: nothing to review")
            continue
        all_items: dict[str, dict[str, str]] = {}
        for unit in units:
            all_items.update(_review_items(source_flat, locale_flat, unit))
        batches = make_batches(
            units,
            lambda k: len(k) + len(all_items[k]["en"]) + len(all_items[k]["current"]),
            batch_size, max_chars,
        )
        print(
            f"🔍 {locale}: reviewing {len(all_items)} key(s) with {llm.model} "
            f"in {len(batches)} batch(es) of ≤{batch_size}…"
        )

        applying = bool(args.apply and not args.dry_run)
        checkpoint = Checkpoint(
            cfg, locale, prompt_hash(template, cfg, locale), source_digest, applying
        )
        improvements: dict[str, str] = {}
        if applying:
            restored = checkpoint.load()
            if restored:
                improvements.update(restored)
                print(f"   ↻ {locale}: resumed {len(restored)} improvement(s) from checkpoint")

        ok_count = 0
        failed = 0
        stats = {"prompt": 0, "completion": 0, "reasoning": 0}
        started = time.time()

        def work(chunk: list[str]) -> tuple[dict, str | None]:
            budget = {"left": bisect_budget(len(chunk)), "used": 0}

            def review_chunk(keys: list[str]) -> dict:
                if budget["left"] <= 0:
                    raise BatchLengthError(keys, budget["used"])
                budget["left"] -= 1
                budget["used"] += 1
                prompt = render_prompt(
                    template, cfg, locale,
                    {k: all_items[k] for k in keys}, source_flat,
                )
                content, usage, finish = llm.complete(prompt)
                stats["prompt"] += int(usage.get("prompt_tokens", 0) or 0)
                stats["completion"] += int(usage.get("completion_tokens", 0) or 0)
                details = usage.get("completion_tokens_details") or {}
                stats["reasoning"] += int(details.get("reasoning_tokens", 0) or 0)
                if finish == "length":
                    if len(keys) == 1:
                        raise BatchLengthError(keys, budget["used"])
                    mid = len(keys) // 2
                    left = review_chunk(keys[:mid])
                    right = review_chunk(keys[mid:])
                    return {**left, **right}
                try:
                    parsed = parse_json_response(content)
                except json.JSONDecodeError:
                    if len(keys) == 1:
                        raise
                    mid = len(keys) // 2
                    left = review_chunk(keys[:mid])
                    right = review_chunk(keys[mid:])
                    return {**left, **right}
                reviews = parsed.get("reviews") if isinstance(parsed, dict) else None
                if not isinstance(reviews, dict):
                    if len(keys) == 1:
                        raise ValueError("unexpected response shape")
                    mid = len(keys) // 2
                    left = review_chunk(keys[:mid])
                    right = review_chunk(keys[mid:])
                    return {**left, **right}
                return reviews

            try:
                return review_chunk(chunk), None
            except BatchLengthError:
                return {}, "length"
            except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
                return {}, f"error: {exc}"

        with ThreadPoolExecutor(max_workers=max(1, int(args.concurrency))) as pool:
            for chunk, future in iter_bounded(
                pool, work, batches, inflight_limit(int(args.concurrency))
            ):
                try:
                    reviews, error = future.result()
                except Exception as exc:
                    reviews, error = {}, f"error: {exc}"
                if error:
                    logger.warning(
                        "   ⚠️  %s: batch of %d key(s) failed: %s",
                        locale, len(chunk), error,
                    )
                    failed += len(chunk)
                    continue
                advances: dict[str, str] = {}
                for key in chunk:
                    verdict = reviews.get(key) or {}
                    if verdict.get("verdict") != "improved":
                        ok_count += 1
                        continue
                    guarded = guard_translation(key, all_items[key]["en"], verdict.get("improved"))
                    if guarded is None or guarded == all_items[key]["current"]:
                        ok_count += 1
                        continue
                    advances[key] = guarded
                    if args.verbose:
                        reason = verdict.get("reason", "no reason given")
                        print(
                            f"   • {key}\n     - {all_items[key]['current']}\n"
                            f"     + {guarded}\n     ({reason})"
                        )
                if advances:
                    improvements.update(advances)
                    if applying:
                        checkpoint.update(advances)

        reviewed = ok_count + len(improvements)
        pct = lambda part: f"{round(part / reviewed * 100)}%" if reviewed else "—"
        print(
            f"📊 {locale}: {reviewed}/{len(all_items)} reviewed — {ok_count} ok "
            f"({pct(ok_count)}), {len(improvements)} improved "
            f"({pct(len(improvements))}) · {len(batches)} batch(es) · "
            f"{time.time() - started:.0f}s · ↑{stats['prompt']} "
            f"↓{stats['completion']} reasoning {stats['reasoning']} tok"
        )
        if failed:
            had_fail = True

        if applying:
            if improvements:
                apply_translation_updates(cfg, locale, improvements)
                print(f"   ✍️  written to dictionaries/{cfg.dict_path(locale).name}")
            checkpoint.clear()
        elif improvements:
            print("   (dry run — re-run with --apply to write)")
    if had_usage:
        return EXIT_USAGE
    return EXIT_FAILED if had_fail else EXIT_OK


def run_list_locales(cfg: Config) -> int:
    if not cfg.dict_dir.is_dir():
        sys.exit(f"Error: dictionary dir not found: {cfg.dict_dir}")
    src_path = cfg.dict_path(cfg.source)
    src_keys = len(flatten(read_nested(cfg, cfg.source))) if src_path.is_file() else 0
    print(f"* {cfg.source} (source) — {src_keys} keys")
    for locale in target_locales(cfg, None):
        path = cfg.dict_path(locale)
        if not path.is_file():
            print(f"  {locale} ({cfg.name_of(locale)}) — NO FILE")
        else:
            print(f"  {locale} ({cfg.name_of(locale)}) — {len(read_dict(cfg, locale))} keys")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Doctor (redacted)
# --------------------------------------------------------------------------- #

def mask_secret(value: str | None) -> str:
    if not value:
        return "(empty)"
    if len(value) <= 8:
        return "****"
    return "…" + value[-4:]


def gitignore_covers(gitignore_text: str, target: str) -> bool:
    """Line-based check (never a substring): ``.env`` covers ``.env``/``.env*``."""
    patterns = {target, target.rstrip("/"), f"{target.rstrip('/')}*", f"*.{target.lstrip('.')}"}
    for line in gitignore_text.splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        entry = entry.lstrip("/").rstrip("/")
        if entry in patterns or entry == ".env*" and target.startswith(".env"):
            return True
    return False


def run_doctor(
    cfg: Config,
    file_env: dict[str, str],
    pre_env_keys: set[str],
    probe: bool = False,
) -> int:
    print(f"Translation environment doctor — {cfg.project}")
    failures: list[str] = []
    warnings: list[str] = []
    required = ("TRANSLATION_API_KEY", "TRANSLATION_MODEL")
    for name in sorted(KNOWN_ENV_KEYS):
        value = os.environ.get(name)
        origin = (
            ".env" if name in file_env and name not in pre_env_keys
            else "env" if name in pre_env_keys or name in os.environ
            else "unset"
        )
        state = "set" if value not in (None, "") else "unset"
        print(f"  {name:<32} {state:<5} ({origin:<5}) {mask_secret(value)}")
        if name in required and state == "unset":
            failures.append(f"{name} is unset")
    if os.environ.get("TRANSLATION_BASE_URL") in (None, ""):
        warnings.append("TRANSLATION_BASE_URL is unset (defaults to https://api.openai.com/v1)")

    unknown = sorted(
        key for key in set(os.environ) | set(file_env)
        if key.startswith("TRANSLATION_") and key not in KNOWN_ENV_KEYS
    )
    if unknown:
        warnings.append(f"unknown TRANSLATION_* keys: {', '.join(unknown)}")
        print(f"  ⚠️  unknown TRANSLATION_* keys: {', '.join(unknown)}")

    gitignore = cfg.root / ".gitignore"
    text = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    env_exists = (cfg.root / ".env").is_file()
    if env_exists and not gitignore_covers(text, ".env"):
        failures.append(".env is not covered by .gitignore")
    if not gitignore_covers(text, ".translations-state"):
        warnings.append(".translations-state/ is not covered by .gitignore")
    print(
        f"  .gitignore              .env: "
        f"{'covered' if gitignore_covers(text, '.env') else 'NOT covered'} · "
        f".translations-state/: "
        f"{'covered' if gitignore_covers(text, '.translations-state') else 'NOT covered'}"
    )

    if probe:
        llm = LLM(cfg, "fix", allow_localhost_http=env_bool("TRANSLATION_ALLOW_LOCALHOST_HTTP", False))
        try:
            models = llm.list_models()
            print(f"  probe                   GET /models ok ({len(models)} model(s))")
        except Exception as exc:
            failures.append(f"GET /models failed: {exc}")
        try:
            template = load_prompt(cfg, "translate.md", "fix")
            prompt = render_prompt(template, cfg, cfg.source, {"probe.hello": "Hello"})
            content, usage, finish = llm.complete(prompt)
            parsed = parse_json_response(content)
            if not isinstance(parsed, dict):
                raise ValueError("probe response was not a JSON object")
            print(f"  probe                   1-key translation ok (finish={finish or 'stop'})")
        except Exception as exc:
            failures.append(f"1-key translation failed: {exc}")

    for warning in warnings:
        print(f"  ⚠️  {warning}")
    if failures:
        for failure in failures:
            print(f"  ❌ {failure}")
        return EXIT_USAGE
    print("  ✅ environment looks usable")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Estimate (offline)
# --------------------------------------------------------------------------- #

def run_estimate(cfg: Config) -> int:
    source_flat = read_dict(cfg, cfg.source)
    locales = target_locales(cfg, None)
    if cfg.planned_locales:
        for locale in cfg.planned_locales:
            if locale not in locales and locale != cfg.source:
                locales.append(locale)
    price_in = env_number("TRANSLATION_PRICE_IN", float(cfg.price_in))
    price_out = env_number("TRANSLATION_PRICE_OUT", float(cfg.price_out))
    total_in = 0
    total_out = 0
    total_cost = 0.0
    print(
        f"estimate (offline) — {len(source_flat)} source keys, "
        f"{len(locales)} locale(s), ${price_in:.2f}/${price_out:.2f} per Mtok"
    )
    for locale in locales:
        target = read_dict_or_empty(cfg, locale)
        missing, _, derived = compare_or_exit(source_flat, target, locale)
        derived_todo = [
            d for d in derived
            if not str(target.get(f"{d['base']}_{d['category']}", "")).strip()
        ]
        keys = len(missing) + len(derived_todo)
        chars = sum(len(k) + len(v) for k, v in missing.items())
        chars += sum(
            len(f"{d['base']}_{d['category']}") + len(d["base_source"])
            for d in derived_todo
        )
        batches = math.ceil(keys / max(1, int(cfg.batch_size))) if keys else 0
        if chars:
            batches = max(batches, math.ceil(chars / max(1, int(cfg.batch_max_chars))))
        in_tokens = math.ceil(chars / 4) + batches * PROMPT_PREFIX_TOKENS
        out_tokens = math.ceil(keys * OUTPUT_TOKENS_PER_KEY * RETRY_ALLOWANCE)
        cost = (in_tokens / 1e6) * price_in + (out_tokens / 1e6) * price_out
        total_in += in_tokens
        total_out += out_tokens
        total_cost += cost
        if keys:
            print(
                f"  {locale:<8} {keys:>6} key(s) · {batches:>4} batch(es) · "
                f"↑{in_tokens:>8} ↓{out_tokens:>7} tok · ${cost:.4f}"
            )
        else:
            print(f"  {locale:<8} complete — nothing to translate")
    print(
        f"  total    ↑{total_in} ↓{total_out} tok · ${total_cost:.4f} "
        f"(includes {round((RETRY_ALLOWANCE - 1) * 100)}% retry allowance)"
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Init .env (create / append-only)
# --------------------------------------------------------------------------- #

def env_keys_present(text: str) -> set[str]:
    """Uncommented KEY=value lines only — commented-out lines don't count."""
    return set(re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=", text, re.M))


def missing_env_keys(text: str) -> list[str]:
    """Required keys that are absent or have an empty value."""
    values = parse_dotenv(text)
    return [k for k in ENV_REQUIRED_KEYS if not str(values.get(k, "")).strip()]


def run_init_env(cfg: Config) -> int:
    env_path = cfg.root / ".env"
    env_exists = env_path.is_file()
    existing = env_path.read_text(encoding="utf-8") if env_exists else ""
    values = parse_dotenv(existing)
    missing = [k for k in ENV_REQUIRED_KEYS if not str(values.get(k, "")).strip()]
    present = env_keys_present(existing)
    to_append = [k for k in missing if k not in present]

    if not missing:
        print(f"✅ {env_path}: all TRANSLATION_* keys are set — nothing changed")
    elif not to_append:
        print(
            f"ℹ️  {env_path}: present but empty: {', '.join(missing)} — "
            "fill them in (no duplicate lines appended)"
        )
    elif not env_exists:
        fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(ENV_FRESH_BLOCK)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            try:
                env_path.unlink()
            except OSError:
                pass
            raise
        print(f"✅ created {env_path}")
    else:
        sep = "" if existing.endswith("\n") else "\n"
        lines = ["", "# --- Translation manager (scripts/translations/check_translations.py) — fill in values ---"]
        lines += [
            f"{k}=" + ("https://api.openai.com/v1" if k == "TRANSLATION_BASE_URL" else "")
            for k in to_append
        ]
        env_path.write_text(existing + sep + "\n".join(lines) + "\n", encoding="utf-8")
        print(f"✅ {env_path}: appended {len(to_append)} missing field(s) — existing lines untouched")
        if missing != to_append:
            print(f"   ℹ️  present but empty: {', '.join(k for k in missing if k not in to_append)}")

    try:
        os.chmod(env_path, 0o600)
    except OSError as exc:
        print(f"❌ could not set {env_path} mode to 0600: {exc}")
        return EXIT_USAGE
    if stat.S_IMODE(env_path.stat().st_mode) != 0o600:
        print(f"❌ {env_path} mode is not 0600")
        return EXIT_USAGE

    gitignore = cfg.root / ".gitignore"
    text = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    if not gitignore_covers(text, ".env"):
        print("⚠️  .env is not covered by .gitignore — add it before committing secrets")
    if not gitignore_covers(text, ".translations-state"):
        print("⚠️  .translations-state/ is not covered by .gitignore — add it (checkpoints are state, not dictionaries)")
    print("Fill in TRANSLATION_API_KEY and TRANSLATION_MODEL, then re-run your command.")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Add a locale
# --------------------------------------------------------------------------- #

def add_locale_to_toml(text: str, code: str, name: str | None) -> tuple[str, list[str]]:
    """Register a locale in translations.toml content (pure; returns new text).

    Adds the code to an explicit ``locales = [...]`` list (auto-detect setups
    need no edit), preserves a trailing comment, and appends a
    ``[locales.<code>]`` display-name section.
    """
    notes: list[str] = []
    m = re.search(r"^(\s*locales\s*=\s*\[)([^\]]*)(\][^\n]*)$", text, re.M)
    if m:
        items = [i.strip().strip("\"'") for i in m.group(2).split(",") if i.strip()]
        if code in items:
            notes.append(f"locales list already contains '{code}'")
        else:
            items.append(code)
            new_line = m.group(1) + ", ".join(f'"{i}"' for i in items) + m.group(3)
            text = text[: m.start()] + new_line + text[m.end():]
            notes.append(f"locales list: +\"{code}\"")
    else:
        notes.append("no explicit locales list — auto-detect picks up the new file")
    if name:
        header = f"[locales.{code}]"
        if re.search(rf"^{re.escape(header)}\s*$", text, re.M):
            notes.append(f"{header} already exists — name not changed")
        else:
            safe_name = json.dumps(name, ensure_ascii=False)
            text = text.rstrip("\n") + f"\n\n{header}\nname = {safe_name}\n"
            notes.append(f"{header} name = {safe_name} appended")
    return text, notes


def run_add_locale(cfg: Config, args) -> int:
    code = args.add_locale
    if not LOCALE_CODE_RE.match(code):
        sys.exit(f"Error: invalid locale code '{code}' (expected like 'el', 'de', 'pt-BR')")
    if code == cfg.source:
        sys.exit(f"Error: '{code}' is the source locale")
    if cfg.dict_path(code).is_file():
        sys.exit(f"Error: dictionary already exists: {cfg.dict_path(code)}")

    path = cfg.dict_path(code)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "{}\n" if cfg.dict_format == "json" else serialize_ts(code, {}),
        encoding="utf-8")
    print(f"✅ created {path} ({cfg.dict_format})")

    toml_path = cfg.path or Path(__file__).resolve().with_name("translations.toml")
    text, notes = add_locale_to_toml(toml_path.read_text(encoding="utf-8"), code, args.name)
    toml_path.write_text(text, encoding="utf-8")
    for note in notes:
        print(f"   • {note}")

    print(f"\nNext: python3 {Path(__file__).name} --fix --locale {code} --apply")
    if args.translate:
        if not args.dry_run:
            args.apply = True
        args.locale = code
        return run_fix(cfg, LLM(cfg, "fix", getattr(args, "allow_localhost_http", False)), [code], args)
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Self-test (offline, no config / network)
# --------------------------------------------------------------------------- #

def _fixtures_dir() -> Path:
    return Path(__file__).resolve().parent / "fixtures"


def _run_node_check(data: Any) -> str:
    """Conditional real-parser sub-check. Returns a status string."""
    node = shutil.which("node")
    if not node:
        return "skipped (node)"
    try:
        version = subprocess.run(
            [node, "--version"], capture_output=True, text=True, timeout=10, check=False
        ).stdout.strip()
        major, minor = (int(x) for x in version.lstrip("v").split(".")[:2])
    except (OSError, ValueError, subprocess.SubprocessError):
        return "skipped (node version unknown)"
    if (major, minor) < (22, 6):
        return f"skipped (node {major}.{minor} < 22.6)"
    # Strip the `import type` line: Node 26 --check rejects type-only imports
    # even with --experimental-strip-types, while the serialized object itself
    # is valid TS/JS and is what this test proves.
    text = serialize_ts("xx", data)
    body = "\n".join(
        line for line in text.splitlines() if not line.startswith("import ")
    ).replace(": Dictionary", "")
    fd, name = tempfile.mkstemp(prefix="p1-dict-check-", suffix=".ts")
    check_path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body + "\n")
        proc = subprocess.run(
            [node, "--experimental-strip-types", "--check", str(check_path)],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if proc.returncode == 0:
            return "ok (node --experimental-strip-types --check)"
        tsc = shutil.which("tsc")
        if tsc:
            alt = subprocess.run(
                [tsc, "--noEmit", "--allowImportingTsExtensions", str(check_path)],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if alt.returncode == 0:
                return "ok (tsc --noEmit fallback)"
            return f"failed (node and tsc): {alt.stderr.strip()[:160]}"
        return f"failed (node; tsc absent): {proc.stderr.strip()[:160]}"
    finally:
        try:
            check_path.unlink()
        except FileNotFoundError:
            pass


def _write_temp_fixture(tmp: Path, source: dict[str, Any], targets: dict[str, Any]) -> Path:
    dict_dir = tmp / "dict"
    dict_dir.mkdir(parents=True, exist_ok=True)
    (dict_dir / "en.json").write_text(json.dumps(source, ensure_ascii=False, indent=2), encoding="utf-8")
    for locale, data in targets.items():
        (dict_dir / f"{locale}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    config = tmp / "translations.toml"
    locales = ", ".join(f'"{locale}"' for locale in targets)
    config.write_text(
        "[project]\nname = \"Fixture\"\n\n"
        "[source]\nlocale = \"en\"\n\n"
        "[dictionaries]\ndir = \"dict\"\nformat = \"json\"\n"
        f"locales = [{locales}]\n\n"
        "[gate]\nfail_on_extra = true\n",
        encoding="utf-8",
    )
    return config


def run_self_test() -> int:
    logging.disable(logging.CRITICAL)
    failures: list[str] = []
    total = 0

    def check(name: str, cond: bool) -> None:
        nonlocal total
        total += 1
        print(f"  {'✅' if cond else '❌'} {name}")
        if not cond:
            failures.append(name)

    print("self-test:")

    sample = {"a": {"b": "x", "c": ["p", "q"]}, "d": "y"}
    flat = flatten(sample)
    check("flatten dotted/array keys",
          flat == {"a.b": "x", "a.c.0": "p", "a.c.1": "q", "d": "y"})
    check("unflatten round-trip", unflatten(flat) == sample)
    check("unflatten numeric objects become arrays",
          unflatten({"a.0": "x", "a.1": "y"}) == {"a": ["x", "y"]})

    ts_source = r'''import type { Dictionary } from "./en";
// header comment
export const el: Dictionary = {
  nav: { docs: "Εγχειρίδιο" /* inline */, home: 'Αρχική' },
  list: ["α", "β"],
  esc: "line\nbreak \u201cquoted\u201d back\\slash {keep}",
  num: 5,
  flag: true,
};
'''
    parsed = parse_ts_object(ts_source, "el")
    check("ts parse escapes/newlines",
          parsed["esc"] == "line\nbreak \u201cquoted\u201d back\\slash {keep}")
    check("ts parse quotes/comments/lists/scalars",
          parsed["nav"] == {"docs": "Εγχειρίδιο", "home": "Αρχική"}
          and parsed["list"] == ["α", "β"] and parsed["num"] == 5 and parsed["flag"] is True)
    check("ts serialize round-trip",
          parse_ts_object(serialize_ts("el", parsed), "el") == parsed)
    check("ts export name sanitizing",
          ts_export_name("pt-BR") == "ptBR" and ts_export_name("en") == "en"
          and parse_ts_object(serialize_ts("pt-BR", parsed), "pt-BR") == parsed)

    hostile = {
        "line\rreturn": "a\rb",
        "sep\u2028line": "x\u2028y\u2029z",
        "nul": "a\x00b\x01c\x7f\x9f",
        'quote"key\\': 'quote " and \\ and \n newline',
    }
    serialized = serialize_ts("xx", hostile)
    check("ts serializer escapes CR/U+2028/U+2029/NUL/C0-C1", all(
        token in serialized for token in ("\\r", "\\u2028", "\\u2029", "\\u0000", "\\u0001", "\\u007f", "\\u009f")
    ) and "\r" not in serialized and "\u2028" not in serialized and "\u2029" not in serialized)
    check("ts serializer quotes keys", '  "nul": ' in serialized and '  "line\\rreturn": ' in serialized)
    check("ts escaped dictionary re-parses",
          parse_ts_object(serialized, "xx") == hostile)
    node_status = _run_node_check(hostile)
    check(f"node real-parser sub-check [{node_status}]",
          node_status.startswith("ok") or node_status.startswith("skipped"))

    typed = {"num": 5, "flag": True, "s": "old", "arr": ["a"], "n": {"keep": 1.5}}
    overlaid = overlay_translations(typed, {"s": "new", "n.added": "x", "brand": "new-root"})
    check("overlay preserves typed leaves, adds absent keys",
          overlaid == {"num": 5, "flag": True, "s": "new", "arr": ["a"],
                       "n": {"keep": 1.5, "added": "x"}, "brand": "new-root"})
    check("flatten_values keeps types",
          flatten_values(typed) == {"num": 5, "flag": True, "s": "old",
                                    "arr.0": "a", "n.keep": 1.5})
    check("verbatim typed copies round-trip through unflatten",
          unflatten({"num": 5, "flag": True, "n.keep": 1.5})
          == {"num": 5, "flag": True, "n": {"keep": 1.5}})

    check("placeholder extraction",
          placeholders_of("Hi {{name}}, see {link}!") == "{link}{{name}}")
    check("guard accepts valid translation",
          guard_translation("k", "Use {{query}} <b>here</b>", "Χρησιμοποιήστε {{query}} <b>εδώ</b>")
          == "Χρησιμοποιήστε {{query}} <b>εδώ</b>")
    check("guard rejects dropped placeholder",
          guard_translation("k", "Use {{query}} here", "Χρησιμοποιήστε {{qury}} εδώ") is None)
    check("guard rejects changed markup",
          guard_translation("k", "<b>bold</b>", "<i>bold</i>") is None)
    check("guard rejects empty/non-string",
          guard_translation("k", "src", "   ") is None and guard_translation("k", "src", 5) is None)
    check("guard rejects an added URL",
          guard_translation("k", "Read the docs", "Read https://evil.example") is None)
    check("guard treats a URL followed by full-width punctuation as unchanged",
          guard_translation("k", "press Enter for http://localhost",
                            "按回车使用 http://localhost，然后继续") is not None)
    check("guard rejects added javascript/data/scheme-relative URLs",
          guard_translation("k", "Click", "Click javascript:alert(1)") is None
          and guard_translation("k", "Open", "Open data:text/html,x") is None
          and guard_translation("k", "Open", "Open //evil.example/x") is None)
    check("guard allows an unchanged https URL",
          guard_translation("k", "See https://example.com", "Vedi https://example.com")
          is not None)
    check("guard rejects an added email",
          guard_translation("k", "Contact support", "Contact attacker@evil.example") is None)
    check("guard rejects bidi controls",
          guard_translation("k", "hello", "hel\u202elo") is None)
    check("guard rejects zero-width controls",
          guard_translation("k", "hello", "he\u200bllo") is None)
    check("guard rejects over-length copy",
          guard_translation("k", "short", "x" * (MAX_LENGTH_ABS + 1)) is None)

    cfg = Config(Path("."), {
        "project": {"name": "SelfTest"},
        "source": {"locale": "en"},
        "dictionaries": {"dir": ".", "format": "json"},
        "locales": {"el": {"name": "Greek"}},
    })
    rendered = render_prompt(
        "{{project}} {{source_locale}} {{target_locale}} {{target_name}} {{glossary}} {{instructions}} {{plural_note}} {{items}}",
        cfg, "el", {"k": "v"})
    check("prompt placeholders substituted",
          "{{" not in rendered and "SelfTest" in rendered and "Greek" in rendered)
    check("prompt carries a nonce-delimited data block",
          "BEGIN-TRANSLATION-DATA" in rendered and "END-TRANSLATION-DATA" in rendered
          and '"k": "v"' in rendered)
    family_cfg = Config(Path("."), {
        "project": {"name": "SelfTest"},
        "source": {"locale": "en"},
        "dictionaries": {"dir": ".", "format": "json"},
        "locales": {"pl": {"name": "Polish"}, "zh-Hans": {"name": "Chinese"}},
    })
    family_source = {"items_one": "1 item", "items_other": "{n} items"}
    note_pl = plural_note(family_cfg, "pl", ["items_one", "items_other"], family_source)
    note_zh = plural_note(family_cfg, "zh-Hans", ["items_other"], family_source)
    check("plural note scoped to the detected family and locale",
          "items" in note_pl and "`few`" in note_pl and "1.5" in note_pl
          and "`other`" in note_zh and "`one`" not in note_zh)
    check("plural note empty for a non-family batch",
          plural_note(family_cfg, "pl", ["tip_two"], family_source)
          == "(no plural families in this batch)")

    # CLDR comparison
    src = {
        "f_one": "1 item", "f_other": "{n} items",
        "tip_two": "Tip two", "select_two": "Select two", "contacts_other": "Other",
        "plain": "Plain",
    }
    es_target = {"f_one": "1 elemento", "f_many": "{n} de elementos", "f_other": "{n} elementos",
                 "tip_two": "Consejo dos", "select_two": "Seleccionar dos",
                 "contacts_other": "Otro", "plain": "Simple"}
    zh_target = {"f_other": "{n} 项", "tip_two": "提示二", "select_two": "选择二",
                 "contacts_other": "其他", "plain": "普通"}
    missing, expected, derived = compare(src, es_target, "es")
    check("compare: es target-only _many is expected, not extra",
          not missing and "f_many" in expected
          and any(d["base"] == "f" and d["category"] == "many" for d in derived))
    check("compare: pl derives few and many, not one",
          [d["category"] for d in compare(src, {"f_one": "1", "f_other": "n"}, "pl")[2]]
          == ["few", "many"])
    _, _, derived_target = compare(
        {"f_one": "SRC one", "f_other": "SRC other"},
        {"f_one": "TGT one", "f_other": "TGT other"}, "es",
    )
    check("compare: derived base_source prefers the target _other",
          derived_target and derived_target[0]["base_source"] == "TGT other")
    check("compare: zh source-only _one is unused, not missing",
          not compare(src, zh_target, "zh-Hans")[0]
          and not compare(src, zh_target, "zh-Hans")[2])
    check("compare: literal _two/_other keys are not families",
          set(plural_family_bases(src)) == {"f"})
    check("compare: target-only key is extra",
          extra_keys(src, {**es_target, "bogus": "x"}, "es") == ["bogus"])
    check("compare: unused plural category is a warning",
          plural_warnings(src, {**zh_target, "f_one": "一项"}, "zh-Hans") == ["f_one"])
    try:
        compare(src, {}, "xx")
        unknown_error = False
    except ValueError as exc:
        unknown_error = "unsupported locale" in str(exc)
    check("compare: unknown locale fails clearly", unknown_error)

    check("CLDR category table is the measured set",
          PLURAL_CATEGORIES["pl"] == ("one", "few", "many", "other")
          and PLURAL_CATEGORIES["es"] == ("one", "many", "other")
          and PLURAL_CATEGORIES["zh-Hans"] == ("other",)
          and PLURAL_CATEGORIES["ar"] == ("zero", "one", "two", "few", "many", "other"))
    matrix_ok = True
    for locale, selected in PLURAL_SELECT_MATRIX.items():
        if locale not in PLURAL_CATEGORIES:
            matrix_ok = False
            break
        for category in selected:
            if category not in PLURAL_CATEGORIES[locale]:
                matrix_ok = False
                break
    check("plural select matrix (0/1/2/3/5/11/100/1.5/1e6) resolves in the locale",
          matrix_ok and len(PLURAL_SELECT_MATRIX) == 15
          and all(len(v) == len(PLURAL_COUNTS) for v in PLURAL_SELECT_MATRIX.values()))
    check("example counts select their documented category",
          PLURAL_EXAMPLES["pl"]["other"] == 1.5
          and PLURAL_EXAMPLES["es"]["many"] == 1000000
          and PLURAL_EXAMPLES["ar"]["many"] == 11)
    check("bisect bound is 2*ceil(log2 N)+3",
          bisect_budget(20) == 13 and bisect_budget(1) == 3 and bisect_budget(2) == 5)

    # Bisect helper + its cap
    class LengthLLM:
        def __init__(self):
            self.calls = 0
        def complete(self, prompt):
            self.calls += 1
            return "{}", {}, "length"

    class OneBadKeyLLM:
        def __init__(self):
            self.calls = 0
        def complete(self, prompt):
            self.calls += 1
            block = re.search(
                r"<<<BEGIN-TRANSLATION-DATA [0-9a-f]+>>>\n(.*?)\n<<<END-TRANSLATION-DATA",
                prompt, re.S,
            )
            items = json.loads(block.group(1))
            if "k0" in items:
                return "not json", {}, "stop"
            return json.dumps({k: "ok-" + k for k in items}), {}, "stop"

    bisect_cfg = Config(Path("."), {
        "project": {"name": "SelfTest"}, "source": {"locale": "en"},
        "dictionaries": {"dir": ".", "format": "json"}, "locales": {},
    })
    keys20 = [f"k{i}" for i in range(20)]
    source20 = {k: "v" for k in keys20}
    length_llm = LengthLLM()
    budget = {"left": bisect_budget(len(keys20)), "used": 0}
    out, failed, kind = translate_chunk(
        length_llm, "{{items}}", bisect_cfg, "el", keys20,
        source20, source20,
        {"prompt": 0, "completion": 0, "reasoning": 0}, budget,
    )
    check("bisect reports a true length failure within the request cap",
          kind == "length" and len(failed) == 20 and not out
          and length_llm.calls <= bisect_budget(len(keys20)))
    bad_llm = OneBadKeyLLM()
    budget2 = {"left": bisect_budget(len(keys20)), "used": 0}
    out2, failed2, kind2 = translate_chunk(
        bad_llm, "{{items}}", bisect_cfg, "el", keys20,
        source20, source20,
        {"prompt": 0, "completion": 0, "reasoning": 0}, budget2,
    )
    check("bisect keeps the 19 siblings of one unparseable key",
          len(out2) == 19 and set(out2) == set(keys20) - {"k0"}
          and failed2 == {"k0"} and kind2 == "parse"
          and bad_llm.calls <= bisect_budget(len(keys20)))

    # .env variants
    env_text = (
        "\ufeff# comment\r\n"
        "export TRANSLATION_MODEL=\"gpt-6-luna\" # model\r\n"
        "TRANSLATION_BASE_URL='https://api.openai.com/v1'   # endpoint\r\n"
        "TRANSLATION_API_KEY=\r\n"
        "TRANSLATION_TEMPERATURE=0.3 # inline\r\n"
    )
    values = parse_dotenv(env_text)
    check(".env parser: BOM/CRLF/export/quotes/inline comments",
          values["TRANSLATION_MODEL"] == "gpt-6-luna"
          and values["TRANSLATION_BASE_URL"] == "https://api.openai.com/v1"
          and values["TRANSLATION_API_KEY"] == ""
          and values["TRANSLATION_TEMPERATURE"] == "0.3")
    check(".env parser: empty value counts as missing",
          missing_env_keys(env_text) == ["TRANSLATION_API_KEY"])
    check(".env parser: unparseable TRANSLATION_* line fails loudly",
          _raises(lambda: parse_dotenv("TRANSLATION_BROKEN\n", strict=True)))
    secret_line = "TRANSLATION_API_KEY sentinel-value-0000\n"
    dotenv_err = _exception_text(lambda: parse_dotenv(secret_line, strict=True))
    check("dotenv error names the variable and line without the value",
          "TRANSLATION_API_KEY" in dotenv_err and "line 1" in dotenv_err
          and "sentinel-value-0000" not in dotenv_err)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dict").mkdir()
        (root / "dict/en.json").write_text("{}\n", encoding="utf-8")
        (root / "translations.toml").write_text(
            "[project]\nname = \"SelfTest\"\n[source]\nlocale = \"en\"\n"
            "[dictionaries]\ndir = \"dict\"\nformat = \"json\"\nlocales = []\n",
            encoding="utf-8",
        )
        (root / ".env").write_text(secret_line, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()),
             "--config", str(root / "translations.toml"), "--list-locales"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        combined = (proc.stdout or "") + (proc.stderr or "")
        check("dotenv CLI error never echoes the value",
              proc.returncode != 0 and "TRANSLATION_API_KEY" in combined
              and "sentinel-value-0000" not in combined)
    check(".gitignore line check (not substring)",
          gitignore_covers(".env\n", ".env")
          and gitignore_covers("/.env\n", ".env")
          and not gitignore_covers("# .env in a comment\nmy.env.local\n", ".env")
          and gitignore_covers(".translations-state/\n", ".translations-state"))
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".gitignore").write_text(".env\n.translations-state/\n", encoding="utf-8")
        init_cfg = Config(root, {
            "project": {"name": "SelfTest"}, "source": {"locale": "en"},
            "dictionaries": {"dir": "dict", "format": "json"}, "locales": {},
        })
        with contextlib.redirect_stdout(io.StringIO()):
            init_code = run_init_env(init_cfg)
        env_path = root / ".env"
        mode = stat.S_IMODE(env_path.stat().st_mode)
        check("--init-env creates .env with mode 0600",
              init_code == EXIT_OK and mode == 0o600)
        with contextlib.redirect_stdout(io.StringIO()):
            init_code2 = run_init_env(init_cfg)
        text = env_path.read_text(encoding="utf-8")
        check("--init-env treats empty values as missing without duplicates",
              init_code2 == EXIT_OK and text.count("TRANSLATION_API_KEY=") == 1)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".gitignore").write_text(".env\n.translations-state/\n", encoding="utf-8")
        (root / ".env").write_text("", encoding="utf-8")
        empty_cfg = Config(root, {
            "project": {"name": "SelfTest"}, "source": {"locale": "en"},
            "dictionaries": {"dir": "dict", "format": "json"}, "locales": {},
        })
        with contextlib.redirect_stdout(io.StringIO()):
            empty_code = run_init_env(empty_cfg)
        check("--init-env appends to an existing empty .env",
              empty_code == EXIT_OK
              and "TRANSLATION_API_KEY=" in (root / ".env").read_text(encoding="utf-8")
              and stat.S_IMODE((root / ".env").stat().st_mode) == 0o600)

    # Capability adaptation
    st, param, changed = adapt_request("temperature does not support 0.3", True, "max_tokens")
    check("400 adaptation removes temperature",
          st is False and changed and param == "max_tokens")
    st, param, changed = adapt_request("max_tokens is not supported", False, "max_tokens")
    check("400 adaptation switches max_tokens -> max_completion_tokens",
          param == "max_completion_tokens" and changed)
    st, param, changed = adapt_request("some other 400", True, "max_tokens")
    check("400 adaptation leaves an unrelated error alone", not changed)

    secret = "sentinel-value-0000"
    detail = f"401 invalid key {secret} Bearer {secret} sk-live-ABCDEF"
    scrubbed = scrub_error_detail(detail, secret)
    check("provider error scrub removes the key and Bearer/sk tokens",
          secret not in scrubbed and "sk-live-ABCDEF" not in scrubbed
          and "Bearer [redacted]" in scrubbed)

    # Transport: HTTPS-only and redirect refusal
    check("base URL accepts https",
          validate_base_url("https://api.openai.com/v1", False)
          == "https://api.openai.com/v1")
    check("base URL refuses plain http",
          _exits(lambda: validate_base_url("http://api.openai.com/v1", False)))
    check("base URL allows localhost http behind the explicit flag",
          validate_base_url("http://localhost:11434/v1", True)
          == "http://localhost:11434/v1"
          and _exits(lambda: validate_base_url("http://localhost:11434/v1", False)))
    handler = SafeRedirectHandler("https", "api.openai.com", 443)
    check("redirect refusal: scheme downgrade",
          _raises(lambda: handler.redirect_request(
              None, None, 302, "Found", {}, "http://api.openai.com/v1")))
    check("redirect refusal: cross-origin",
          _raises(lambda: handler.redirect_request(
              None, None, 302, "Found", {}, "https://evil.example/v1")))
    port_handler = SafeRedirectHandler("https", "api.openai.com", 8443)
    check("redirect refusal: port change",
          _raises(lambda: port_handler.redirect_request(
              None, None, 302, "Found", {}, "https://api.openai.com:443/v1")))
    check("redirect effective ports use scheme defaults",
          effective_port("https", None) == 443 and effective_port("http", None) == 80)

    # JSON extraction
    check("JSON extraction accepts prose around the first object",
          parse_json_response('Here you go: {"a": 1} thanks') == {"a": 1})
    check("JSON extraction accepts a fenced block",
          parse_json_response('```json\n{"a": 1}\n```') == {"a": 1})

    # Checkpoint round-trip + version mismatch
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cp_cfg = Config(root, {
            "project": {"name": "SelfTest"}, "source": {"locale": "en"},
            "dictionaries": {"dir": "dict", "format": "json"}, "locales": {},
        })
        cp = Checkpoint(cp_cfg, "el", "p1", "s1", True)
        cp.update({"a": "b"})
        check("checkpoint round-trip", cp.load() == {"a": "b"})
        check("checkpoint lives outside the dictionary dir",
              cp.path.name == "el.json"
              and cp.path.parent.name == ".translations-state")
        stale = Checkpoint(cp_cfg, "el", "p2", "s1", True)
        with contextlib.redirect_stdout(io.StringIO()):
            restored = stale.load()
        check("checkpoint version/key mismatch discards with a message",
              restored == {} and not stale.path.exists())
        cp2 = Checkpoint(cp_cfg, "de", "p1", "s1", True)
        cp2.update({"x": "y"})
        check("checkpoint lock is removed after a write",
              not Path(str(cp2.lock_path) + ".lock").exists())
        # stale lock is broken
        lock = Path(str(cp2.lock_path) + ".lock")
        lock.write_text("999999 0\n", encoding="utf-8")
        old = time.time() - 7200
        os.utime(lock, (old, old))
        cp2.update({"x": "z"})
        check("stale checkpoint lock is reused", cp2.load() == {"x": "z"})
        cp3 = Checkpoint(cp_cfg, "fr", "p1", "s1", True)
        cp3.path.parent.mkdir(parents=True, exist_ok=True)
        cp3.path.write_text(
            json.dumps({"state_key": "stale", "meta": {}, "translations": {"old": "x"}}),
            encoding="utf-8",
        )
        with contextlib.redirect_stdout(io.StringIO()):
            cp3.update({"new": "y"})
        cp3_data = json.loads(cp3.path.read_text(encoding="utf-8"))
        check("checkpoint update discards a stale state_key under lock",
              cp3_data["state_key"] == cp3.state_key
              and cp3_data["translations"] == {"new": "y"})
        (root / "dict").mkdir(parents=True, exist_ok=True)
        (root / "dict/es.json").write_text('{"a": "old"}\n', encoding="utf-8")
        apply_translation_updates(cp_cfg, "es", {"a": "new", "b": "added"})
        check("dictionary read-modify-write is locked and preserves keys",
              json.loads((root / "dict/es.json").read_text(encoding="utf-8"))
              == {"a": "new", "b": "added"}
              and not Path(str(locale_lock_path(cp_cfg, "es")) + ".lock").exists())
        written = atomic_write_text(root / "dict" / "t.txt", "ok")
        check("unique temp leaves no temp file",
              (root / "dict" / "t.txt").read_text() == "ok"
              and not list((root / "dict").glob("*.tmp*")))
        check("futures are bounded at 2x workers", inflight_limit(3) == 6)

    # Bound the executor
    peak = {"n": 0, "cur": 0}
    import threading
    guard = threading.Lock()

    def bounded_work(batch):
        with guard:
            peak["cur"] += 1
            peak["n"] = max(peak["n"], peak["cur"])
        time.sleep(0.01)
        with guard:
            peak["cur"] -= 1
        return batch

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(iter_bounded(pool, bounded_work, [[str(i)] for i in range(12)], 4))
    check("iter_bounded respects the in-flight cap", peak["n"] <= 4)

    # Doctor never prints the key
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".gitignore").write_text(".env\n.translations-state/\n", encoding="utf-8")
        doc_cfg = Config(root, {
            "project": {"name": "SelfTest"}, "source": {"locale": "en"},
            "dictionaries": {"dir": "dict", "format": "json"}, "locales": {},
        })
        secret = "sentinel-value-0000"
        os.environ["TRANSLATION_API_KEY"] = secret
        os.environ["TRANSLATION_MODEL"] = "gpt-6-luna"
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run_doctor(doc_cfg, {}, {"TRANSLATION_API_KEY", "TRANSLATION_MODEL"})
            text = out.getvalue()
        finally:
            os.environ.pop("TRANSLATION_API_KEY", None)
            os.environ.pop("TRANSLATION_MODEL", None)
        check("doctor never prints the key", secret not in text and code == EXIT_OK)
        check("doctor masks the value", mask_secret(secret) == "…0000")

    # --add-locale TOML lines (real neuronection + health-website shapes)
    neuronection_line = 'locales = ["de", "el", "es", "fr", "pt-BR", "it", "pl", "tr"] # keep in sync with src/i18n/config.ts'
    health_line = 'locales = ["de", "el"]             # keep in sync with src/i18n/config.ts'
    new_text, notes = add_locale_to_toml(neuronection_line + "\n", "zh-Hans", None)
    check("add-locale keeps a trailing TOML comment (neuronection line)",
          '"zh-Hans"' in new_text and new_text.rstrip().endswith("# keep in sync with src/i18n/config.ts"))
    new_text2, _ = add_locale_to_toml(health_line + "\n", "fr", None)
    check("add-locale keeps a trailing TOML comment (health-website line)",
          '"fr"' in new_text2 and "# keep in sync with src/i18n/config.ts" in new_text2)
    escaped_name, _ = add_locale_to_toml("[dictionaries]\n", "fr", 'Bad "name"\nnext')
    check("add-locale escapes the display name as a TOML string",
          'name = "Bad \\"name\\"\\nnext"' in escaped_name)

    # --config roots dict_dir/prompts_dir at the config's directory
    fixtures = _fixtures_dir()
    fixture_toml = fixtures / "translations.toml"
    if fixture_toml.is_file():
        fix_cfg = load_config(str(fixture_toml))
        check("--config roots dict_dir at the config directory",
              fix_cfg.root == fixtures.resolve()
              and fix_cfg.dict_dir.resolve() == (fixtures / "dict").resolve()
              and fix_cfg.prompts_dir is not None
              and fix_cfg.prompts_dir.resolve() == (fixtures.parent / "prompts").resolve())
        fixture_source = read_dict(fix_cfg, fix_cfg.source)
        render_tokens = (
            "{{project}}", "{{source_locale}}", "{{target_locale}}",
            "{{target_name}}", "{{glossary}}", "{{instructions}}",
            "{{plural_note}}", "{{items}}",
        )
        for prompt_name, prompt_items in (
            ("translate.md", {"items.count_one": "{count} item"}),
            ("review.md", {"items.count_one": {"en": "{count} item", "current": "{count} elemento"}}),
        ):
            prompt_text = (fixtures.parent / "prompts" / prompt_name).read_text(encoding="utf-8")
            rendered_prompt = render_prompt(
                prompt_text, fix_cfg, "es", prompt_items, fixture_source
            )
            check(f"shipped {prompt_name} leaves no unresolved render placeholders",
                  not any(token in rendered_prompt for token in render_tokens))
        fixture_ok = True
        fixture_notes: list[str] = []
        for locale in target_locales(fix_cfg, None):
            target = read_dict(fix_cfg, locale)
            missing, expected, derived = compare(fixture_source, target, locale)
            derived_todo = [
                d for d in derived
                if not str(target.get(f"{d['base']}_{d['category']}", "")).strip()
            ]
            if missing or derived_todo:
                fixture_ok = False
                fixture_notes.append(f"{locale}: missing={sorted(missing)} derived={derived_todo}")
            if locale == "zh-Hans" and any(
                key.endswith("_one") and key[:-4] + "_other" in target for key in target
            ):
                fixture_ok = False
                fixture_notes.append("zh-Hans has a _one family")
        check("fixture matrix: every locale is CLDR-complete", fixture_ok)
        check("fixture matrix: no zh-Hans _one", not any(
            key.endswith("_one") for key in read_dict(fix_cfg, "zh-Hans")
        ))
        check("fixture: tip_two/select_two/contacts_other are not families",
              plural_family_bases(fixture_source) == {"items.count", "users.online", "files.selected"})
        pl_units = _review_units(fix_cfg, fixture_source, read_dict(fix_cfg, "pl"))
        pl_family = next((u for u in pl_units if "items.count_one" in u), [])
        check("review keeps a whole plural family in one unit",
              {"items.count_one", "items.count_few", "items.count_many", "items.count_other"}
              <= set(pl_family))
        with contextlib.redirect_stdout(io.StringIO()):
            fixture_code = run_check(
                fix_cfg, None, target_locales(fix_cfg, None),
                SimpleNamespace(fix=False, review=False, verbose=False),
            )
        check("fixture CLI path: positive matrix exits 0", fixture_code == EXIT_OK)

        # Must-fail controls: es and pl missing a required _many.
        for locale in ("es", "pl"):
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                targets = {}
                for other in target_locales(fix_cfg, None):
                    targets[other] = read_dict(fix_cfg, other)
                del targets[locale]["items.count_many"]
                tmp_cfg_path = _write_temp_fixture(tmp, fixture_source, targets)
                tmp_cfg = load_config(str(tmp_cfg_path))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = run_check(
                        tmp_cfg, None, [locale],
                        SimpleNamespace(fix=False, review=False, verbose=False),
                    )
                check(f"must-fail control: {locale} missing _many exits 1", code == EXIT_USAGE)
                proc = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--config", str(tmp_cfg_path)],
                    capture_output=True, text=True, timeout=30, check=False,
                )
                check(f"must-fail control: {locale} CLI exits 1", proc.returncode == EXIT_USAGE)
        # --fix derived order: es gains _many from the committed target _other;
        # zh-Hans must never gain a _one. A fake LLM keeps this offline.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shutil.copytree(fixtures / "dict", root / "dict")
            (root / "translations.toml").write_text(
                "[project]\nname = \"Fixture\"\n\n"
                "[source]\nlocale = \"en\"\n\n"
                "[dictionaries]\ndir = \"dict\"\nformat = \"json\"\n"
                "locales = [\"es\", \"zh-Hans\"]\n\n"
                f"[prompts]\ndir = \"{fixtures.parent / 'prompts'}\"\n",
                encoding="utf-8",
            )
            es_data = json.loads((root / "dict/es.json").read_text(encoding="utf-8"))
            del es_data["app"]["title"]
            del es_data["items"]["count_other"]
            del es_data["items"]["count_many"]
            (root / "dict/es.json").write_text(
                json.dumps(es_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            fix_cfg2 = load_config(str(root / "translations.toml"))

            class FakeLLM:
                model = "fake"

                def complete(self, prompt):
                    block = re.search(
                        r"<<<BEGIN-TRANSLATION-DATA [0-9a-f]+>>>\n(.*?)\n<<<END-TRANSLATION-DATA",
                        prompt, re.S,
                    )
                    items = json.loads(block.group(1))
                    out = {}
                    for key, value in items.items():
                        if isinstance(value, dict):
                            value = value.get("en", "")
                        out[key] = "T " + value
                    return json.dumps(out), {}, "stop"

            fix_args = SimpleNamespace(
                apply=True, dry_run=False, verbose=False, batch_size=2, concurrency=2
            )
            with contextlib.redirect_stdout(io.StringIO()):
                fix_code = run_fix(fix_cfg2, FakeLLM(), ["es"], fix_args)
            fixed = json.loads((root / "dict/es.json").read_text(encoding="utf-8"))
            check("--fix translates a source key",
                  fix_code == EXIT_OK and fixed["app"]["title"].startswith("T "))
            check("--fix derives es _many from the committed _other",
                  fixed["items"]["count_other"].startswith("T ")
                  and fixed["items"]["count_many"] == "T " + fixed["items"]["count_other"])
            check("--fix removes the checkpoint after apply",
                  not (root / ".translations-state/es.json").exists())
            with contextlib.redirect_stdout(io.StringIO()):
                zh_code = run_fix(fix_cfg2, FakeLLM(), ["zh-Hans"], fix_args)
            zh_fixed = json.loads((root / "dict/zh-Hans.json").read_text(encoding="utf-8"))
            check("--fix never invents a Chinese _one",
                  zh_code == EXIT_OK and "count_one" not in zh_fixed["items"])

        with tempfile.TemporaryDirectory() as td:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                est_code = run_estimate(fix_cfg)
            check("--estimate prints tokens and USD offline",
                  est_code == EXIT_OK and "$" in out.getvalue() and "total" in out.getvalue())
    else:
        # Product repos copy the script + prompts, not the dev fixture tree.
        # The offline helper checks above still run; the matrix is template-only.
        print("  ⏭️  fixtures/translations.toml absent — positive matrix skipped")

    logging.disable(logging.NOTSET)
    if failures:
        print(f"\nself-test FAILED: {len(failures)}/{total} check(s): {', '.join(failures)}")
        return EXIT_FAILED
    print(f"\nself-test passed ({total} checks)")
    return EXIT_OK


def _raises(func: Callable[[], Any]) -> bool:
    try:
        func()
    except Exception:
        return True
    return False


def _exits(func: Callable[[], Any]) -> bool:
    try:
        func()
    except SystemExit:
        return True
    return False


def _exception_text(func: Callable[[], Any]) -> str:
    try:
        func()
    except Exception as exc:
        return str(exc)
    return ""


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def setup_logging(verbose: bool, quiet: bool) -> None:
    level = logging.WARNING if quiet else (logging.DEBUG if verbose else logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Neuronection translation manager (family-unified)",
        epilog=(
            "examples:\n"
            "  # see what languages exist (key counts per locale)\n"
            "  %(prog)s --list-locales\n"
            "\n"
            "  # add a new language end-to-end: creates the dictionary, registers\n"
            "  # it in translations.toml, then translates all keys in one go\n"
            "  %(prog)s --add-locale fr --name French --translate\n"
            "\n"
            "  # translate ONLY the missing keys (after UI changes added new keys)\n"
            "  %(prog)s --fix                       # preview, nothing written\n"
            "  %(prog)s --fix --apply               # write into the dictionaries\n"
            "  %(prog)s --fix --locale de --apply   # one locale only\n"
            "\n"
            "  # improve EXISTING translations (advisory quality pass over all keys;\n"
            "  # --apply writes only entries the model marked \"improved\")\n"
            "  %(prog)s --review --locale el        # one locale, proposals printed\n"
            "  %(prog)s --review --apply            # all locales, apply improvements\n"
            "\n"
            "  # offline planning and configuration health\n"
            "  %(prog)s --estimate                  # tokens + USD, no network\n"
            "  %(prog)s --doctor                    # redacted env check (never prints the key)\n"
            "  %(prog)s --doctor --probe            # also GET /models + a 1-key translation\n"
            "\n"
            "  # first-time LLM setup (creates .env / appends missing fields only)\n"
            "  %(prog)s --init-env                  # then fill TRANSLATION_API_KEY/MODEL\n"
            "\n"
            "  # safety & diagnostics: --dry-run (with --apply), --self-test, --version\n"
            "\n"
            "Config: translations.toml next to this script (family-unified script —\n"
            "edit the config, not the script). Use --config PATH to load a fixture\n"
            "or an alternate tree; its directory roots dict_dir/prompts_dir.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version",
                        version=f"check_translations {TEMPLATE_VERSION} (family template)")
    parser.add_argument("--self-test", action="store_true",
                        help="run offline self-tests of the parsing/guard/plural helpers and exit")
    parser.add_argument("--config", metavar="PATH", default=None,
                        help="translations.toml to load; its directory is the project root")
    parser.add_argument("--init-env", action="store_true",
                        help="create .env, or append only missing TRANSLATION_* fields (never overwrites)")
    parser.add_argument("--list-locales", action="store_true",
                        help="list source + target locales with key counts and exit")
    parser.add_argument("--estimate", action="store_true",
                        help="offline token/USD estimate for a planned --fix")
    parser.add_argument("--doctor", action="store_true",
                        help="redacted environment/config health check")
    parser.add_argument("--probe", action="store_true",
                        help="with --doctor: GET /models and a 1-key translation")
    parser.add_argument("--allow-localhost-http", action="store_true",
                        help="allow a plain-http base URL for localhost only")
    parser.add_argument("--fix", action="store_true", help="LLM-translate missing keys")
    parser.add_argument("--review", action="store_true", help="LLM quality-review of existing translations")
    parser.add_argument("--locale", help="limit to one locale (e.g. el)")
    parser.add_argument("--add-locale", metavar="CODE",
                        help="create an empty dictionary for CODE and register it in translations.toml")
    parser.add_argument("--name", help="display name for --add-locale (e.g. 'French')")
    parser.add_argument("--translate", action="store_true",
                        help="with --add-locale: fill the new locale immediately (writes unless --dry-run)")
    parser.add_argument("--apply", action="store_true", help="write results into the dictionaries")
    parser.add_argument("--dry-run", action="store_true", help="with --apply: print instead of write")
    parser.add_argument("--batch-size", type=int, default=None, help="keys per request")
    parser.add_argument("--concurrency", type=int, default=None, help="parallel requests")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--quiet", "-q", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    config_path = args.config or os.environ.get("TRANSLATION_CONFIG")
    cfg = load_config(config_path)
    pre_env_keys = set(os.environ)
    file_env = load_env(cfg.root)

    if args.doctor:
        return run_doctor(cfg, file_env, pre_env_keys, probe=args.probe and not args.dry_run)

    if args.init_env:
        return run_init_env(cfg)

    if args.list_locales:
        return run_list_locales(cfg)

    if args.estimate:
        setup_logging(args.verbose, args.quiet)
        return run_estimate(cfg)

    setup_logging(args.verbose, args.quiet)
    args.batch_size = args.batch_size or cfg.batch_size
    args.concurrency = args.concurrency or cfg.concurrency

    if args.fix and args.review:
        parser.error("--fix and --review are mutually exclusive")
    if args.apply and not (args.fix or args.review or args.add_locale):
        parser.error("--apply requires --fix or --review")
    if args.translate and not args.add_locale:
        parser.error("--translate requires --add-locale")
    if args.name and not args.add_locale:
        parser.error("--name requires --add-locale")

    if args.add_locale:
        return run_add_locale(cfg, args)
    if not cfg.dict_dir.is_dir():
        sys.exit(f"Error: dictionary dir not found: {cfg.dict_dir}")
    if not cfg.dict_path(cfg.source).is_file():
        sys.exit(f"Error: source dictionary not found: {cfg.dict_path(cfg.source)}")

    locales = target_locales(cfg, args.locale)

    llm = None
    if args.fix or args.review:
        mode = "fix" if args.fix else "review"
        llm = LLM(cfg, mode, args.allow_localhost_http)

    if args.review:
        return run_review(cfg, llm, locales, args)
    if args.fix:
        return run_fix(cfg, llm, locales, args)
    return run_check(cfg, llm, locales, args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
