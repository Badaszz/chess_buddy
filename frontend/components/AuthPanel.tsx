"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, describeError, type Account, type AdminDashboard } from "@/lib/api";
import { useAuth } from "@/lib/auth";

export function AuthPanel() {
  const { session, loading, error: authError, signInWithGoogle, signOut } = useAuth();
  const [account, setAccount] = useState<Account | null>(null);
  const [dashboard, setDashboard] = useState<AdminDashboard | null>(null);
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const profile = await api.account();
    setAccount(profile);
    if (profile.is_admin) setDashboard(await api.adminDashboard());
    else setDashboard(null);
  }, []);

  useEffect(() => {
    if (!session) return;
    let active = true;
    api.account()
      .then(async (profile) => {
        const admin = profile.is_admin ? await api.adminDashboard() : null;
        if (active) {
          setAccount(profile);
          setDashboard(admin);
        }
      })
      .catch((e) => { if (active) setError(describeError(e)); });
    return () => { active = false; };
  }, [session]);

  const addEmail = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      await api.addAllowedEmail(email.trim());
      setEmail("");
      await refresh();
    } catch (e) {
      setError(describeError(e));
    }
  };

  const setRestriction = async (enabled: boolean) => {
    setError(null);
    try {
      await api.setAllowlistOnly(enabled);
      await refresh();
    } catch (e) {
      setError(describeError(e));
    }
  };

  const removeEmail = async (value: string) => {
    setError(null);
    try {
      await api.removeAllowedEmail(value);
      await refresh();
    } catch (e) {
      setError(describeError(e));
    }
  };

  const currentAccount = account?.user_id === session?.user.id ? account : null;
  const currentDashboard = currentAccount?.is_admin ? dashboard : null;

  return (
    <section className="app-panel flex flex-col gap-3 p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-semibold text-blue-950">Account</h2>
          {!session && <p className="muted-blue text-xs">Sign in to ask the coach; playing chess stays available anonymously.</p>}
        </div>
        {session
          ? <button className="blue-control px-3 py-1" onClick={() => void signOut()}>Sign out</button>
          : <button className="blue-primary px-3 py-1" disabled={loading} onClick={() => void signInWithGoogle()}>
              {loading ? "Loading…" : "Sign in with Google"}
            </button>}
      </div>
      {session && (
        <p className="text-xs text-neutral-600">
          Signed in as {session.user.email ?? "Google account"}
          {currentAccount?.unlimited
            ? " · unlimited questions"
            : currentAccount && ` · ${Math.max(0, 5 - currentAccount.questions_today)} of 5 daily questions remain (1 every 10 minutes)`}
        </p>
      )}
      {currentAccount && (
        <div className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-5">
          <p>Games: <b>{currentAccount.games_played}</b></p>
          <p>W / L / D: <b>{currentAccount.wins} / {currentAccount.losses} / {currentAccount.draws}</b></p>
          <p>Win rate: <b>{currentAccount.win_rate === null ? "—" : `${currentAccount.win_rate}%`}</b></p>
          <p>Loss / draw rate: <b>{currentAccount.loss_rate === null ? "—" : `${currentAccount.loss_rate}% / ${currentAccount.draw_rate}%`}</b></p>
          <p>Questions today: <b>{currentAccount.questions_today}</b></p>
        </div>
      )}
      {(authError || error) && <p className="text-xs text-red-600">{error ?? authError}</p>}

      {currentAccount?.is_admin && currentDashboard && (
        <div className="flex flex-col gap-3 border-t border-blue-100 pt-3">
          <h3 className="font-semibold text-blue-950">Administrator</h3>
          <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={currentDashboard.allowlist_only} onChange={(e) => void setRestriction(e.target.checked)} />
            Only allow Gmail addresses on the unlimited list
          </label>
          <p className="text-xs text-neutral-600">
            Daily LLM budget: {currentDashboard.llm.tokens_reserved_today} / {currentDashboard.llm.daily_token_limit} output tokens reserved.
          </p>
          <form onSubmit={addEmail} className="flex gap-2">
            <input value={email} onChange={(e) => setEmail(e.target.value)} type="email" required
                   placeholder="name@gmail.com" className="chat-input min-w-0 flex-1 px-2 py-1" />
            <button className="blue-control px-2 py-1">Add unlimited Gmail</button>
          </form>
          <ul className="flex flex-col gap-1">
            {currentDashboard.allowed_emails.map((value) => (
              <li key={value} className="flex items-center justify-between gap-2 text-xs">
                <span>{value}</span>
                {value !== currentAccount.email && <button className="text-red-700 underline" onClick={() => void removeEmail(value)}>Remove</button>}
              </li>
            ))}
          </ul>
          <div className="max-w-full overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead><tr><th className="py-1 pr-3">Account</th><th className="pr-3">Questions</th><th className="pr-3">Games</th><th className="pr-3">W / L / D</th><th>W / L / D rates</th></tr></thead>
              <tbody>
                {currentDashboard.users.map((row) => (
                  <tr key={row.user_id} className="border-t border-blue-50">
                    <td className="py-1 pr-3">{row.email}{row.is_admin ? " (admin)" : ""}</td>
                    <td className="pr-3">{row.questions_asked}</td>
                    <td className="pr-3">{row.games_played}</td>
                    <td className="pr-3">{row.wins} / {row.losses} / {row.draws}</td>
                    <td>{row.win_rate ?? "—"}% / {row.loss_rate ?? "—"}% / {row.draw_rate ?? "—"}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
