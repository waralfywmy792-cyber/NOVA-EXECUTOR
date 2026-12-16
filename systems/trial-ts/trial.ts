/**
 * Trial countdown helpers (TypeScript, interface side).
 *
 * Mirrors the Python trial core: a 10-minute countdown, warning
 * thresholds at 120s and 30s, and a locked state at zero.  Pure
 * functions only; the server remains the source of truth for lock.
 */

export type TrialStatus = "none" | "active" | "locked" | "activated";

export interface TrialView {
  status: TrialStatus;
  remainingSeconds: number;
  countdown: string;
  warning: "none" | "soon" | "urgent" | "locked";
  summaryAr: string;
}

export const DEFAULT_TRIAL_SECONDS = 10 * 60;
export const WARN_SOON_SECONDS = 120;
export const WARN_URGENT_SECONDS = 30;

export function formatCountdown(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const minutes = Math.floor(safe / 60);
  const seconds = safe % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

export function trialView(
  status: TrialStatus,
  expiresAtMs: number | null,
  nowMs: number,
): TrialView {
  if (status === "activated") {
    return { status, remainingSeconds: 0, countdown: "00:00",
             warning: "none", summaryAr: "الحساب مفعّل، مفيش قفل تجربة." };
  }
  if (status !== "active" || expiresAtMs === null) {
    return { status, remainingSeconds: 0, countdown: "00:00",
             warning: status === "locked" ? "locked" : "none",
             summaryAr: status === "locked"
               ? "التجربة خلصت واتقفلت. فعّل عشان تكمل."
               : "مفيش تجربة بدأت لسه." };
  }
  const remaining = Math.max(0, Math.ceil((expiresAtMs - nowMs) / 1000));
  if (remaining === 0) {
    return { status: "locked", remainingSeconds: 0, countdown: "00:00",
             warning: "locked",
             summaryAr: "التجربة خلصت واتقفلت. فعّل عشان تكمل." };
  }
  const warning = remaining <= WARN_URGENT_SECONDS ? "urgent"
    : remaining <= WARN_SOON_SECONDS ? "soon" : "none";
  return { status, remainingSeconds: remaining,
           countdown: formatCountdown(remaining), warning,
           summaryAr: `التجربة شغالة، فاضل ${formatCountdown(remaining)}.` };
}
