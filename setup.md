# Deployment setup: Supabase, Render, and Vercel

Chess Buddy uses Supabase for Google OAuth and PostgreSQL, Render for the FastAPI/Stockfish backend, and Vercel for the Next.js frontend.

## 1. Create Supabase project and configure Google OAuth

1. Create a Supabase project and save its project URL, anon/publishable key, and database connection string.
2. In Google Cloud Console, configure the OAuth consent screen and create a **Web application** OAuth client.
3. Add this authorized redirect URI to the Google OAuth client:

   ```text
   https://<project-ref>.supabase.co/auth/v1/callback
   ```

4. In Supabase, open **Authentication → Providers → Google**, enable Google, and enter the Google client ID and secret.
5. In **Authentication → URL Configuration**, set the Site URL to `http://localhost:3000` for the first local test. Add local and future production URLs to the Redirect URLs list, for example:

   ```text
   http://localhost:3000
   https://<your-vercel-domain>
   https://<your-custom-domain>
   ```

   Add any Vercel preview URLs that need OAuth testing. Keep Google as the enabled sign-in provider; the backend accepts Google-provider access tokens only. The Google OAuth client's redirect URI remains Supabase's `/auth/v1/callback`; `localhost:3000` is the app redirect configured in Supabase.

## 2. Test locally before deploying

The local backend uses SQLite by default, so you can test the app without connecting to Supabase PostgreSQL or deploying to Render. A Supabase project is still needed to test Google sign-in and protected coaching features. Anonymous play and analysis also work without Supabase credentials.

### Prepare local environment

From the repository root, install the backend and frontend dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Set-Location frontend
npm ci
Set-Location ..
```

Create `backend/.env`:

```dotenv
STOCKFISH_PATH=stockfish/stockfish-windows-x86-64-universal.exe
DATABASE_URL=sqlite+aiosqlite:///./chessbuddy.db
ALLOWED_ORIGINS=http://localhost:3000
SUPABASE_URL=https://<project-ref>.supabase.co
# Set this only when Supabase uses HS256 signing; leave blank for asymmetric keys.
SUPABASE_JWT_SECRET=
COACH_ENABLED=true
# Optional. Without these, the coach uses the rule-based options.
GROQ_API_KEY=
GROQ_MODEL=
LLM_MAX_OUTPUT_TOKENS=300
LLM_DAILY_TOKEN_LIMIT=10000
```

The Stockfish path above is for Windows and is relative to the backend working directory. On macOS/Linux, set it to your installed Stockfish executable. Do not put Supabase's service-role key in the frontend or backend environment.

Create `frontend/.env.local`:

```dotenv
NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=<supabase-anon-or-publishable-key>
NEXT_PUBLIC_API_URL=http://localhost:8000
```

The frontend ignores `.env.local` and the backend ignores `.env`; keep real keys in those files only.

### Start both services

In one PowerShell terminal, start the backend from `backend/`:

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second terminal, start the frontend:

```powershell
Set-Location frontend
npm run dev
```

Open `http://localhost:3000`. The first backend startup creates the new account and usage tables in the local SQLite database. Local accounts and games are separate from the production Supabase database.

On Windows, leave off Uvicorn's `--reload` flag for this backend: reload mode selects an event loop that cannot launch the Stockfish subprocess. Restart the backend manually after Python changes.

### Local smoke-test checklist

1. Open `http://localhost:8000/health`; it should return `ok: true`.
2. Before signing in, start an anonymous game, make a move, and check that analysis still works.
3. Sign in with the Gmail account you intend to use as the local administrator. The first Google-authenticated Gmail account to make an API request becomes the local admin and is added to the unlimited list.
4. Open a game while signed in. Check that the profile shows the game and that coaching is available.
5. Without `GROQ_API_KEY` and `GROQ_MODEL`, verify the coach says no LLM response is available and only offers **What are the threats?**, **What should I plan?**, and **Who is better, and why?**. These options use engine/rule-based replies.
6. If testing question throttling manually, sign in with a second Gmail account that is **not** on the unlimited list. Ask once, then ask again immediately; the second request should be rate-limited. Backend tests also cover the five-per-UTC-day ceiling without waiting through the rolling 10-minute window:

   ```powershell
   Set-Location backend
   ..\.venv\Scripts\python.exe -m pytest tests\test_usage.py -q
   ```

7. From the admin panel, add a second Gmail account to the unlimited list and try the access-restriction switch only after checking that the admin remains listed. When restriction is enabled, anonymous play is blocked; turn it off again if you want to continue anonymous testing.
8. To test the daily LLM token cap, configure a working Groq key/model and temporarily set `LLM_DAILY_TOKEN_LIMIT=300` in `backend/.env`. Restart the backend; after one model completion reserves the budget, the chat should switch to rule-based actions. Restore the normal limit afterward. Provider-credit exhaustion is detected when the provider returns a billing/quota error; do not intentionally exhaust a real account to test it.

Once this checklist passes, continue with the Render and Vercel deployment sections. Before going live, change Supabase's Site URL to the Vercel production URL and add that domain to the Redirect URLs.

## 3. Configure and deploy the backend on Render

Create a Render Web Service from this repository using the included `render.yaml` (Docker runtime). Set these environment variables in Render:

| Variable | Value |
| --- | --- |
| `DATABASE_URL` | Supabase PostgreSQL connection string. Prefer the Supabase **session pooler** connection if Render cannot reach the direct IPv6 database endpoint. |
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `SUPABASE_JWT_SECRET` | Supabase legacy JWT secret **only if** the project signs access tokens with HS256. Leave unset for asymmetric signing keys; the backend verifies those through Supabase's JWKS endpoint. Never use the service-role key here. |
| `ALLOWED_ORIGINS` | Comma-separated Vercel production URL and any trusted custom domains |
| `GROQ_API_KEY` | Groq API key (optional; rule-based coach replies are used when missing) |
| `GROQ_MODEL` | Model ID configured for this application |
| `LLM_MAX_OUTPUT_TOKENS` | Maximum output tokens for one model completion (default `300`) |
| `LLM_DAILY_TOKEN_LIMIT` | Global daily output-token reservation budget (default `10000`) |

`render.yaml` also declares the optional `ALLOWED_ORIGIN_REGEX` for trusted preview deployments. Restrict it to your Vercel project rather than using a wildcard. Keep database and provider credentials only in Render's secret environment settings.

On startup, SQLAlchemy creates the account, allowlist, question, game-link, and LLM-usage tables if they do not exist. Existing game/chat tables are retained. The app does not run destructive schema migrations.

### First administrator

After deployment, the **first Google-authenticated Gmail account** to make an API request is stored as the administrator and is added to the unlimited Gmail list. Sign in with the intended administrator account before sharing the public URL; there is no hardcoded admin address or setup secret.

The admin can view accounts, question counts, games and W/L/D rates, add/remove unlimited Gmail addresses, and enable the setting that restricts all app endpoints to listed Gmail accounts. That restriction is off by default.

## 4. Deploy the frontend on Vercel

1. Import the repository in Vercel and set **Root Directory** to `frontend`.
2. Use the Next.js framework preset and the default install/build commands (`npm install`, `npm run build`).
3. Add these environment variables for Preview and Production as appropriate:

   | Variable | Value |
   | --- | --- |
   | `NEXT_PUBLIC_SUPABASE_URL` | Supabase project URL |
   | `NEXT_PUBLIC_SUPABASE_ANON_KEY` | Supabase anon/publishable key (public; never use the service-role key) |
   | `NEXT_PUBLIC_API_URL` | Render backend URL, e.g. `https://chess-buddy-api.onrender.com` |

4. Add the final Vercel domain to Render's `ALLOWED_ORIGINS` and Supabase's Redirect URLs. Redeploy after changing environment variables.

## 5. Auth, usage limits, and fallback behavior

- Google sign-in is required for chat, profile, and admin endpoints. Signed-in browser API requests send the Supabase access token as a bearer JWT; the backend verifies its signature, issuer, audience, and Google provider using PyJWT.
- Anonymous play and analysis continue to work until the admin enables the Gmail-only restriction. When restriction is enabled, all app routes other than `/health` require a listed Gmail account.
- Non-allowlisted users can ask one question in any rolling 10-minute window and five questions per UTC day. Listed Gmail accounts have no question limit. Accepted questions are counted even when LLM replies are unavailable.
- `LLM_MAX_OUTPUT_TOKENS` caps each completion. The global UTC-day token budget reserves the maximum allowed output for each completion before calling the provider, so concurrent calls cannot exceed the configured budget. Reservations are conservative and are not refunded when a reply uses fewer tokens.
- If the app token budget or the provider's daily credits are exhausted, the backend pauses LLM calls until the next UTC day. The coach displays that no LLM response is available and offers only three engine/rule-based options: threats, planning, and who is better (with why). The same options work when LLM coaching is disabled or fails.
- Game totals include ongoing games; win/loss/draw rates are calculated from completed games only. Games played anonymously are associated with a signed-in user when that user opens the game's coach/chat.

## 6. Verify deployment

- Render health check: `https://<render-service>/health`
- Open the Vercel app and sign in with the intended first-admin Google account.
- Start an anonymous game, then sign in and open the coach to verify chat and account stats.
- From the admin account, add a test Gmail address and toggle Gmail-only access if needed. Avoid enabling restriction until the admin account appears in the allowlist.
- Test LLM fallback by setting `COACH_ENABLED=false` in Render; restore it after verification.
