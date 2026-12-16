/**
 * Code View client helpers (TypeScript, interface side).
 *
 * Mirrors the Python core's allowlist so the web UI can refuse an
 * obviously bad path before asking the server.  Read-only by design:
 * this module can only build view/search requests, never write ones.
 * The server stays the source of truth and re-checks everything.
 */

export const ALLOWED_DIRS = [
  "nova_api", "web", "docs", "database", "systems", "tests",
] as const;

export const ALLOWED_ROOT_FILES = [
  "README.md", "pyproject.toml", "Dockerfile",
  "Dockerfile.worker", "Procfile",
] as const;

const DENIED_WORDS = [
  "secret", "credential", "password", "private_key", "id_rsa", "token",
];

export interface PathCheck {
  ok: boolean;
  reasonAr: string;
}

export function checkViewPath(raw: string): PathCheck {
  const path = (raw || "").trim();
  if (!path || path.includes("\0") || path.includes("\\")) {
    return { ok: false, reasonAr: "مسار غير صالح." };
  }
  if (path.startsWith("/") || path.split("/").includes("..")) {
    return { ok: false, reasonAr: "ممنوع الخروج بره المشروع." };
  }
  const name = path.split("/").pop()?.toLowerCase() ?? "";
  if (name.startsWith(".env") || name.endsWith(".db")
      || name.endsWith(".pem") || name.endsWith(".key")
      || DENIED_WORDS.some((word) => name.includes(word))) {
    return { ok: false, reasonAr: "الملف ده حساس وممنوع عرضه." };
  }
  const parts = path.split("/");
  if (parts.length === 1) {
    return (ALLOWED_ROOT_FILES as readonly string[]).includes(parts[0])
      ? { ok: true, reasonAr: "قابل للعرض للقراءة فقط." }
      : { ok: false, reasonAr: "الملف ده مش في قائمة العرض." };
  }
  return (ALLOWED_DIRS as readonly string[]).includes(parts[0])
    ? { ok: true, reasonAr: "قابل للعرض للقراءة فقط." }
    : { ok: false, reasonAr: "المجلد ده مش في قائمة العرض." };
}

export function viewUrl(path: string, startLine = 1): string {
  return "/v1/codeview/file?path=" + encodeURIComponent(path)
    + "&start_line=" + Math.max(1, startLine);
}

export function searchUrl(query: string): string {
  return "/v1/codeview/search?q=" + encodeURIComponent(query);
}
