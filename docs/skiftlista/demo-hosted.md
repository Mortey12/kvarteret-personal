# Hosted Skiftlista demo

This branch (`skiftlista/demo-hosted`) exists only on a personal fork. It is never merged into Kvarteret's repository, and Kvarteret's real deployment must never run it.

It is a demo for testers with fake data: Personal on Render (`render.yaml`), Postgres on Neon, the leader page from the website fork's `skiftlista/demo-hosted` branch on Vercel, and the Internbevis app's `skiftlista/demo-hosted` branch as an Android APK from EAS Build in a personal Expo account.

## What the demo adds to Personal

- **Demo login** (`app/auth/demo_login.py`, off unless `DEMO_LOGIN_ENABLED=true`):
  - Everyone with an `@example.dev` email logs in to the app with `DEMO_APP_CODE` (6 digits).
  - Leaders log in at `/login/demo` with `DEMO_ACCESS_CODE`. They can give their own `@example.dev` Admin or Gruppeadmin account; with no email given, they log in as `demo.leder@example.dev`.
  - Personal refuses to start, and refuses every demo login, while any volunteer or user account has an email outside `@example.dev` (`app/auth/demo_guard.py`).
- **Testers** (`scripts/dev/demo_testers.py`):
  - It reads an Excel sheet (Navn, Bar, Rolle, Leder) and adds each tester as an `@example.dev` volunteer, with a verv, valid courses and an approved qualification.
  - Leaders also get an Admin account.
  - It runs the seed's checks first and prints counts only.
- **No PostHog:** with `POSTHOG_ENABLED=false`, nothing is sent to Kvarteret's PostHog.

## Database

On an empty Neon database, in this order:
1. Apply `scripts/dev/supabase_stubs.sql`.
2. Run `scripts/dev/bootstrap.py` with:
   - `APP_ENV=development`
   - `DEV_DATABASE_URL=<neon, postgresql+asyncpg://…?ssl=require>`
   - `DEV_SEED_CONFIRM=<user@host:port/db>`
   - `DEV_ADMIN_EMAIL=demo.leder@example.dev`
3. Run `scripts/dev/demo_testers.py <sheet.xlsx>`, with the same environment and `uv run --with openpyxl`.

## Render settings

`render.yaml` lists them. These are typed in by hand:
- `DATABASE_URL`
- `APP_PUBLIC_BASE_URL` (the service's own https origin)
- `WEBSITE_BASE_URL` (the Vercel site)
- `APP_SECRET_KEY` and `PERSONAL_SIGNING_SECRET` (at least 32 characters each)
- `DEMO_ACCESS_CODE` (at least 12 characters)
- `DEMO_APP_CODE` (6 digits)

## The leader page (Vercel)

- **Root directory:** `apps/web`.
- **Environment:**
  - `SKIFTLISTA_DEMO=1`
  - `PERSONAL_APP_BASE_URL=<Render origin>`
  - `SKIFTLISTA_APP_LINK_BASE=skiftlistademo://`
- **How the login works:** Personal's `/login` and `/static` are rewritten through the site. That way the session cookie belongs to the site, since Render and Vercel share no parent domain.
