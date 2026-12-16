/**
 * VORX frontend helper (TypeScript): the same routing table the Python
 * core uses, so the web UI can preview which systems a command will hit
 * before anything runs.  Routing only -- execution stays on the server,
 * behind authentication and human approval for high-risk steps.
 */

export interface VorxSystem {
  id: string;
  nameAr: string;
  status: "active" | "planned";
  keywords: string[];
  defaultStep: string | null;
}

export const VORX_SYSTEMS: VorxSystem[] = [
  { id: "stealth", nameAr: "نظام التخفي", status: "active",
    keywords: ["تخفي", "اخفي", "نقي", "نقح", "خصوصية", "stealth", "redact"],
    defaultStep: "stealth.redact" },
  { id: "quickreply", nameAr: "نظام الرد السريع", status: "active",
    keywords: ["رد سريع", "رد", "تحية", "quick", "reply"],
    defaultStep: "quickreply.reply" },
  { id: "crypto", nameAr: "نظام التشفير", status: "active",
    keywords: ["تشفير", "شفر", "فك", "مفتاح", "encrypt", "decrypt"],
    defaultStep: "crypto.encrypt" },
  { id: "radar", nameAr: "نظام الرادار", status: "active",
    keywords: ["رادار", "راقب", "حالة", "صحة", "radar", "health", "status"],
    defaultStep: "radar.scan" },
  { id: "trial", nameAr: "نظام التجربة", status: "planned",
    keywords: ["تجربة", "trial"], defaultStep: null },
  { id: "codeview", nameAr: "نظام عرض الكود", status: "planned",
    keywords: ["عرض الكود", "codeview"], defaultStep: null },
];

const PIPELINE_ORDER = ["stealth", "quickreply", "crypto", "radar"];

export interface RoutePreview {
  matched: boolean;
  systems: string[];
  steps: string[];
  summaryAr: string;
}

/** Preview the route for a free-text command, in safe pipeline order. */
export function previewRoute(command: string): RoutePreview {
  const text = (command || "").trim().toLowerCase();
  const matched = VORX_SYSTEMS.filter(
    (system) =>
      system.status === "active" &&
      system.defaultStep !== null &&
      system.keywords.some((word) => text.includes(word)),
  ).sort(
    (a, b) => PIPELINE_ORDER.indexOf(a.id) - PIPELINE_ORDER.indexOf(b.id),
  );
  const systems = matched.map((system) => system.id);
  const steps = matched.map((system) => system.defaultStep as string);
  return {
    matched: systems.length > 0,
    systems,
    steps,
    summaryAr: systems.length
      ? "VORX هيوجه الأمر لـ: " + systems.join("، ")
      : "VORX ملقاش نظام مناسب للأمر ده.",
  };
}

/** Human label for a pipeline status, for the VORX board. */
export function statusLabelAr(status: string): string {
  const labels: Record<string, string> = {
    running: "شغال",
    completed: "خلص بنجاح",
    failed: "وقف بخطأ",
    awaiting_approval: "مستني موافقتك",
  };
  return labels[status] ?? status;
}
