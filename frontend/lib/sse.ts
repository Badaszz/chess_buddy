import { ApiError, BASE, sessionId } from "./api";
import { supabase } from "./supabase";

export interface ChatRequest {
  game_id: string; ply: number; level: "beginner" | "intermediate";
  question?: string; action?: "threats" | "plan" | "who_better" | "explain_move" | "why_not_best";
}
export interface ChatHandlers {
  onToken: (text: string) => void;
  onReplace: () => void;
  onDone: (d: { message_id: number; coach_mood: string; fallback: boolean; fallback_reason: string | null; attempts: number }) => void;
}

export async function streamChat(body: ChatRequest, h: ChatHandlers, signal?: AbortSignal) {
  const sessionResult = supabase ? await supabase.auth.getSession() : null;
  if (sessionResult?.error) {
    throw new ApiError(0, "auth_session", sessionResult.error.message, null);
  }
  const session = sessionResult?.data.session ?? null;
  const headers = new Headers({ "Content-Type": "application/json", "X-Session-Id": sessionId() });
  if (session?.access_token) headers.set("Authorization", `Bearer ${session.access_token}`);
  const res = await fetch(`${BASE}/chat`, {
    method: "POST", signal,
    headers,
    body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) {
    const b = await res.json().catch(() => null);
    throw new ApiError(res.status, b?.code ?? "error", b?.message ?? res.statusText, res.headers.get("Retry-After"));
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i: number;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const ev = /^event: (.+)$/m.exec(frame)?.[1];
      const data = /^data: (.+)$/m.exec(frame)?.[1];
      if (!ev || !data) continue;
      const d = JSON.parse(data);
      if (ev === "token") h.onToken(d.text);
      else if (ev === "replace") h.onReplace();
      else if (ev === "done") h.onDone(d);
    }
  }
}