import { supabase } from "./supabase";

export type Strength = "beginner" | "casual" | "club" | "advanced" | "max";
export type Mood = "normal" | "impressed" | "inaccuracy" | "blunder";
export interface GameStatus { state: "ongoing" | "checkmate" | "stalemate" | "draw" | "resigned"; winner: "white" | "black" | null; reason: string | null }
export interface GamePayload {
  game_id: string; fen: string; player_color: "white" | "black"; strength: Strength;
  status: GameStatus; moves: string[]; pgn: string;
  engine_move?: { san: string; uci: string } | null;
  user_move?: { san: string; classification: string; win_drop: number };
  coach_mood?: Mood;
}
export interface Line { rank: number; eval_cp: number; mate_in: number | null; san: string[]; uci: string[] }
export interface Analysis { eval_cp: number; mate_in: number | null; best_uci: string | null; lines: Line[] }
export interface ReviewRow { ply: number; color: "white" | "black"; san: string; eval_cp: number; mate_in: number | null; win_drop: number; class: string; accuracy: number; best_uci: string | null; best_san: string | null; is_best: boolean }
export interface ReviewResult { moves: ReviewRow[]; eval_graph: number[]; best_uci_by_ply: (string | null)[]; accuracy: { white: number | null; black: number | null } }
export interface Job { status: "queued" | "running" | "done" | "error"; progress: number; total: number; result: ReviewResult | null; error: string | null }
export interface Account {
  user_id: string; email: string; is_admin: boolean; unlimited: boolean;
  questions_today: number; questions_per_10_minutes: number | null; daily_question_limit: number | null;
  games_played: number; completed_games: number; wins: number; losses: number; draws: number;
  win_rate: number | null; loss_rate: number | null; draw_rate: number | null;
  llm: { available: boolean; reason: string | null; tokens_reserved_today: number; daily_token_limit: number; max_output_tokens: number };
}
export interface AdminDashboard {
  allowlist_only: boolean;
  allowed_emails: string[];
  llm: Account["llm"];
  users: Array<{
    user_id: string; email: string; is_admin: boolean; unlimited: boolean;
    created_at: string; last_seen_at: string; questions_asked: number; games_played: number;
    completed_games: number; wins: number; losses: number; draws: number;
    win_rate: number | null; loss_rate: number | null; draw_rate: number | null;
  }>;
}

export const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public retryAfter: string | null) { super(message); }
}

export function sessionId(): string {
  let id = localStorage.getItem("cb_sid");
  if (!id) { id = crypto.randomUUID(); localStorage.setItem("cb_sid", id); }
  return id;
}

async function req<T>(path: string, init: RequestInit = {}): Promise<T> {
  const sessionResult = supabase ? await supabase.auth.getSession() : null;
  if (sessionResult?.error) {
    throw new ApiError(0, "auth_session", sessionResult.error.message, null);
  }
  let res: Response;
  try {
    const headers = new Headers(init.headers);
    if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    headers.set("X-Session-Id", sessionId());
    const session = sessionResult?.data.session ?? null;
    if (session?.access_token) headers.set("Authorization", `Bearer ${session.access_token}`);
    res = await fetch(`${BASE}${path}`, {
      ...init,
      headers,
    });
  } catch {
    throw new ApiError(0, "network", "Can't reach the server. It may be restarting, try again shortly.", null);
  }
  if (!res.ok) {
    const b = await res.json().catch(() => null);
    throw new ApiError(res.status, b?.code ?? "error", b?.message ?? res.statusText, res.headers.get("Retry-After"));
  }
  return res.json();
}

const post = <T,>(p: string, body?: unknown) => req<T>(p, { method: "POST", body: body ? JSON.stringify(body) : undefined });

export const api = {
  createGame: (color: string, strength: Strength) => post<GamePayload>("/games", { color, strength }),
  move: (id: string, uci: string) => post<GamePayload>(`/games/${id}/move`, { uci }),
  resign: (id: string) => post<GamePayload>(`/games/${id}/resign`),
  takeback: (id: string) => post<GamePayload>(`/games/${id}/takeback`),
  analyze: (fen: string, depth: number, multipv: number) => post<Analysis>("/analyze", { fen, depth, multipv }),
  review: (id: string) => post<{ job_id: string }>(`/games/${id}/review`),
  job: (jobId: string) => req<Job>(`/jobs/${jobId}`),
  thread: (id: string, ply: number) => req<{ role: string; content: string }[]>(`/games/${id}/chat?ply=${ply}`),
  account: () => req<Account>("/account"),
  adminDashboard: () => req<AdminDashboard>("/admin/dashboard"),
  setAllowlistOnly: (allowlist_only: boolean) => req<{ allowlist_only: boolean }>("/admin/settings", {
    method: "PUT", body: JSON.stringify({ allowlist_only }),
  }),
  addAllowedEmail: (email: string) => req<{ email: string }>("/admin/allowed-emails", {
    method: "POST", body: JSON.stringify({ email }),
  }),
  removeAllowedEmail: (email: string) => req<{ email: string }>(`/admin/allowed-emails/${encodeURIComponent(email)}`, {
    method: "DELETE",
  }),
};

export const describeError = (e: unknown) =>
  e instanceof ApiError ? (e.code === "engine_busy" ? "Engine is busy, try again in a moment." : e.message) : "Something went wrong.";