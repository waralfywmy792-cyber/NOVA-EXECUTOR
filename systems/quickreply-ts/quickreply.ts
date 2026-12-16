/**
 * Quick Reply client helpers (TypeScript, interface side).
 *
 * Mirrors the Python core's shortcut table so the web UI can answer
 * exact short commands locally, and measures round-trip time for the
 * server path. Pure functions only; no storage of request text.
 */

export type QuickIntent =
  | "greeting" | "thanks" | "status" | "help"
  | "goodbye" | "confirm" | "continue" | "report" | "unknown";

export interface QuickReplyResult {
  intent: QuickIntent;
  reply: string | null;
  source: "shortcut" | "server" | "none";
  durationMs: number;
  needsAi: boolean;
}

const SHORTCUTS: Record<string, QuickIntent> = {
  abilities: "help",
  status: "status",
  health: "status",
  help: "help",
  "مساعده": "help",
  "الحاله": "status",
  "كمل": "continue",
  "تمام": "confirm",
};

const LOCAL_REPLIES: Partial<Record<QuickIntent, { ar: string; en: string }>> = {
  help: {
    ar: "أقدر أساعدك في المحادثة والذاكرة والمهام والأدوات والوكلاء.",
    en: "I can help with chat, memory, tasks, tools and agents.",
  },
  status: {
    ar: "النظام شغال. افتح قسم الرادار للتفاصيل.",
    en: "The system is up. Open the Radar section for details.",
  },
  confirm: { ar: "تمام، اتسجلت موافقتك.", en: "Done, recorded." },
  continue: { ar: "مكمل على طول.", en: "Continuing." },
};

/** Fold Arabic variants the same way the Python core does. */
export function normalize(text: string): string {
  return text
    .toLowerCase()
    .replace(/[ً-ٰٟ]/g, "")
    .replace(/ـ/g, "")
    .replace(/[إأآ]/g, "ا")
    .replace(/ة/g, "ه")
    .replace(/ى/g, "ي")
    .trim()
    .replace(/[.!؟?،,]+$/g, "");
}

export function detectLanguage(text: string): "ar" | "en" {
  const arabic = (text.match(/[؀-ۿ]/g) || []).length;
  const latin = (text.match(/[a-zA-Z]/g) || []).length;
  return arabic >= latin ? "ar" : "en";
}

/** Answer exact shortcuts locally; return null to ask the server. */
export function localShortcut(text: string): QuickReplyResult | null {
  const started = performance.now();
  const intent = SHORTCUTS[normalize(text)];
  if (!intent) return null;
  const reply = LOCAL_REPLIES[intent]?.[detectLanguage(text)] ?? null;
  return {
    intent,
    reply,
    source: "shortcut",
    durationMs: performance.now() - started,
    needsAi: reply === null,
  };
}

/** Ask the server quick-reply endpoint and time the round trip. */
export async function serverQuickReply(
  text: string,
  token: string,
  fetchFn: typeof fetch = fetch,
): Promise<QuickReplyResult> {
  const started = performance.now();
  const res = await fetchFn("/v1/quickreply/reply", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + token,
    },
    body: JSON.stringify({ text }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "quick reply failed");
  return {
    intent: data.intent as QuickIntent,
    reply: data.reply ?? null,
    source: "server",
    durationMs: performance.now() - started,
    needsAi: Boolean(data.needs_ai),
  };
}
