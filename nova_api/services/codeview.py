"""NOVA Code View: read-only project browsing -- شوف بس متلمسش.

The seventh specialised system.  It lists, views and searches project
files through a strict allowlist, and that is all it can do: there is
no write, delete, rename or execute path anywhere in this module.
Every byte shown passes through the Stealth redactor first, so a
secret that happens to sit in a source file is masked before display.
Paths are resolved and must stay inside the project root; sensitive
names (.env, keys, databases, credentials) are refused outright even
inside allowed folders.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from nova_api.services import stealth as stealth_svc

ROOT = Path(__file__).resolve().parents[2]

ALLOWED_DIRS = ("nova_api", "web", "docs", "database", "systems",
                "tests")
ALLOWED_ROOT_FILES = ("README.md", "pyproject.toml", "Dockerfile",
                      "Dockerfile.worker", "Procfile")
ALLOWED_EXTENSIONS = {
    ".py", ".js", ".ts", ".mjs", ".css", ".html", ".sql", ".md",
    ".toml", ".json", ".yml", ".yaml", ".txt", ".svg", ".webmanifest",
    ".mod", ".go", ".rs", ".sh",
}
DENIED_NAMES = {".env", ".env.example", "nova.db", ".gitignore",
                ".dockerignore"}
DENIED_PARTS = (".git", "__pycache__", ".pytest_cache", "node_modules")
DENIED_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".pem", ".key",
                   ".p12", ".pfx", ".pyc", ".log")
DENIED_WORDS = ("secret", "credential", "password", "private_key",
                "id_rsa", "token")
MAX_FILE_BYTES = 512_000
MAX_LINES = 400
MAX_SEARCH_HITS = 50
MAX_LIST = 500


class CodeViewError(ValueError):
    """A view request that must be refused, with an honest reason."""


def _is_denied(relative: Path) -> str | None:
    parts = relative.parts
    if any(part in DENIED_PARTS or part.endswith(".egg-info")
           for part in parts):
        return "المسار ده بره قائمة العرض المسموحة."
    name = relative.name.lower()
    if name in DENIED_NAMES or name.startswith(".env"):
        return "الملف ده حساس وممنوع عرضه."
    if name.endswith(DENIED_SUFFIXES):
        return "نوع الملف ده ممنوع عرضه."
    if any(word in name for word in DENIED_WORDS):
        return "اسم الملف بيوحي إنه حساس، فممنوع عرضه."
    return None


def _resolve(requested: str) -> tuple[Path, Path]:
    """Resolve a requested path or refuse it. Returns (abs, relative)."""
    raw = (requested or "").strip()
    if not raw or "\x00" in raw or "\\" in raw:
        raise CodeViewError("مسار غير صالح.")
    candidate = Path(raw)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise CodeViewError("ممنوع الخروج بره المشروع.")
    resolved = (ROOT / candidate).resolve()
    try:
        relative = resolved.relative_to(ROOT)
    except ValueError:
        raise CodeViewError("ممنوع الخروج بره المشروع.") from None
    reason = _is_denied(relative)
    if reason:
        raise CodeViewError(reason)
    if len(relative.parts) == 1:
        if relative.name not in ALLOWED_ROOT_FILES:
            raise CodeViewError("الملف ده مش في قائمة العرض.")
    elif relative.parts[0] not in ALLOWED_DIRS:
        raise CodeViewError("المجلد ده مش في قائمة العرض.")
    return resolved, relative


def _allowed_file(path: Path, relative: Path) -> bool:
    if _is_denied(relative):
        return False
    if len(relative.parts) == 1:
        return relative.name in ALLOWED_ROOT_FILES
    if relative.parts[0] not in ALLOWED_DIRS:
        return False
    return path.suffix.lower() in ALLOWED_EXTENSIONS or \
        relative.name in ("go.mod", "Dockerfile")


def _iter_files():
    for name in ALLOWED_ROOT_FILES:
        path = ROOT / name
        if path.is_file():
            yield path, Path(name)
    for folder in ALLOWED_DIRS:
        base = ROOT / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(ROOT)
            if _allowed_file(path, relative):
                yield path, relative


def list_files(prefix: str = "", limit: int = MAX_LIST) -> dict:
    """List viewable files, optionally under one allowed prefix."""
    prefix = (prefix or "").strip().strip("/")
    if prefix:
        _resolve(prefix)  # validates allowlist and containment
    files = []
    for path, relative in _iter_files():
        posix = relative.as_posix()
        if prefix and not (posix == prefix
                           or posix.startswith(prefix + "/")):
            continue
        files.append({
            "path": posix,
            "size_bytes": path.stat().st_size,
            "language": _language(relative),
        })
        if len(files) >= max(1, min(limit, MAX_LIST)):
            break
    return {
        "files": files,
        "total": len(files),
        "read_only": True,
        "summary_ar": f"في {len(files)} ملف قابل للعرض للقراءة فقط.",
    }


def _language(relative: Path) -> str:
    return {
        ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript",
        ".mjs": "JavaScript", ".css": "CSS", ".html": "HTML",
        ".sql": "SQL", ".md": "Markdown", ".toml": "TOML",
        ".json": "JSON", ".yml": "YAML", ".yaml": "YAML",
        ".go": "Go", ".rs": "Rust", ".sh": "Bash",
    }.get(relative.suffix.lower(), "Text")


def view_file(requested: str, start_line: int = 1,
              max_lines: int = MAX_LINES) -> dict:
    """View one allowlisted file, redacted, with line numbers."""
    resolved, relative = _resolve(requested)
    if not resolved.is_file() or resolved.is_symlink():
        raise CodeViewError("الملف مش موجود أو مش قابل للعرض.")
    if not _allowed_file(resolved, relative):
        raise CodeViewError("نوع الملف ده مش في قائمة العرض.")
    size = resolved.stat().st_size
    if size > MAX_FILE_BYTES:
        raise CodeViewError("الملف أكبر من حد العرض الآمن.")
    raw = resolved.read_bytes()
    if b"\x00" in raw:
        raise CodeViewError("الملف ده مش نصي، فممنوع عرضه.")
    text = raw.decode("utf-8", errors="replace")
    redacted = stealth_svc.redact(text)
    lines = redacted.text.splitlines()
    start = max(1, start_line)
    count = max(1, min(max_lines, MAX_LINES))
    window = lines[start - 1:start - 1 + count]
    return {
        "path": relative.as_posix(),
        "language": _language(relative),
        "size_bytes": size,
        "total_lines": len(lines),
        "start_line": start,
        "end_line": start + len(window) - 1 if window else start - 1,
        "lines": [{"number": start + index, "text": line}
                  for index, line in enumerate(window)],
        "redacted_total": len(redacted.findings),
        "fingerprint": hashlib.sha256(raw).hexdigest()[:16],
        "read_only": True,
        "summary_ar": (
            f"عرض {relative.as_posix()} للقراءة فقط، "
            f"{len(lines)} سطر، واتخفى {len(redacted.findings)} "
            "عنصر حساس قبل العرض."),
    }


def search(query: str, limit: int = MAX_SEARCH_HITS) -> dict:
    """Search viewable files; hits come from redacted text only."""
    needle = (query or "").strip()
    if len(needle) < 2 or len(needle) > 120:
        raise CodeViewError("كلمة البحث لازم تكون من حرفين لـ120 حرف.")
    lowered = needle.lower()
    hits = []
    cap = max(1, min(limit, MAX_SEARCH_HITS))
    for path, relative in _iter_files():
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        if lowered not in text.lower():
            continue
        redacted_lines = stealth_svc.redact(text).text.splitlines()
        for number, line in enumerate(redacted_lines, start=1):
            if lowered in line.lower():
                hits.append({
                    "path": relative.as_posix(),
                    "line": number,
                    "text": line.strip()[:240],
                })
                if len(hits) >= cap:
                    break
        if len(hits) >= cap:
            break
    return {
        "query": needle,
        "hits": hits,
        "total": len(hits),
        "read_only": True,
        "summary_ar": f"لقينا {len(hits)} نتيجة، وكلها منقحة قبل العرض.",
    }


def stats() -> dict:
    """Counts for the board; no file contents, no paths outside."""
    files = list(_iter_files())
    by_language: dict[str, int] = {}
    total_bytes = 0
    for path, relative in files:
        by_language[_language(relative)] = \
            by_language.get(_language(relative), 0) + 1
        total_bytes += path.stat().st_size
    return {
        "viewable_files": len(files),
        "total_bytes": total_bytes,
        "by_language": by_language,
        "allowed_dirs": list(ALLOWED_DIRS),
        "read_only": True,
        "summary_ar": f"في {len(files)} ملف قابل للعرض للقراءة فقط، "
                      "ومفيش تعديل ولا حذف ولا تنفيذ من النظام ده.",
    }
