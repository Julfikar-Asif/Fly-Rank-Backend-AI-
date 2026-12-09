# Assignment 4: Supabase authentication API

## Project overview

A learning project that builds a FastAPI authentication API backed by Supabase
Auth. Supabase manages account registration, password verification, and
JWT-based sessions. Protected routes verify the caller's access token before
returning user information or handling logout.

## API reference

| Method | Endpoint | Authentication | Purpose | Success |
| --- | --- | --- | --- | --- |
| GET | `/health` | None | Check that the API started with Supabase configured | 200 |
| POST | `/auth/signup` | None | Register with an email and password | 201 |
| POST | `/auth/login` | None | Authenticate and return access/refresh tokens | 200 |
| POST | `/auth/logout` | Bearer access token | Sign out the authenticated session | 204 |
| GET | `/public/info` | None | Return public information | 200 |
| GET | `/protected/profile` | Bearer access token | Return the authenticated user's ID, email, and creation time | 200 |
| GET | `/protected/dashboard` | Bearer access token | Return the protected dashboard response | 200 |

Protected routes return `401` if the token is missing, malformed, invalid, or
expired. A temporary Supabase authentication-service failure returns `502`.
The interactive API reference is generated at `/docs`.

## Setup on Windows PowerShell

Clone the public repository, then enter the Assignment 4 folder:

```powershell
git clone https://github.com/Julfikar-Asif/Fly-Rank-Backend-AI-.git
cd .\Fly-Rank-Backend-AI-\Assignment_4
```

Use Python 3.10 or newer. From the Assignment 4 folder, create and activate a
virtual environment:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Edit `.env` with your Supabase Project URL and publishable (or legacy anon)
key. Never use a service-role key in this app or commit `.env`; it is excluded
by `.gitignore`.

Install the packages and start the server:

```powershell
python -m pip install -r requirements-dev.txt
python main.py
```

Open <http://127.0.0.1:8000/docs> for Swagger UI or
<http://127.0.0.1:8000/health> for the setup check. At startup, the app checks
Supabase Auth's health endpoint before initializing the client. A failed
connection or invalid response prevents the server from starting.

Run the tests with:

```powershell
python -m pytest
```

## Stage 1: Sign up and log in

Start the server, then try these requests in Swagger UI at
<http://127.0.0.1:8000/docs> or in PowerShell with `curl.exe`:

```powershell
curl.exe -i -X POST http://127.0.0.1:8000/auth/signup `
  -H "Content-Type: application/json" `
  -d '{"email":"you@example.com","password":"choose-a-strong-password"}'

curl.exe -i -X POST http://127.0.0.1:8000/auth/login `
  -H "Content-Type: application/json" `
  -d '{"email":"you@example.com","password":"choose-a-strong-password"}'
```

Signup returns `201` and the Supabase user object. If email confirmation is
enabled in Supabase, confirm the signup email before logging in. Login returns
`200` with the user and access/refresh tokens. Treat both tokens as secrets;
do not paste or commit them. Missing or blank fields return `400`; invalid
credentials return `401`.

## Stage 2: Public and protected gates

The public route is available without authentication:

```powershell
curl.exe -i http://127.0.0.1:8000/public/info
```

The protected route requires an `Authorization` header in the form
`Bearer <token>`. A missing or malformed header returns `401`:

```powershell
curl.exe -i http://127.0.0.1:8000/protected/profile
```

## Stage 3: Verify the access token

Log in and copy the returned `access_token`. The profile endpoint asks Supabase
to verify it and returns the account ID, email, and creation time:

```powershell
curl.exe -i -X POST http://127.0.0.1:8000/auth/login `
  -H "Content-Type: application/json" `
  -d '{"email":"you@example.com","password":"choose-a-strong-password"}'

curl.exe -i http://127.0.0.1:8000/protected/profile `
  -H "Authorization: Bearer paste-your-access-token-here"
```

A missing or malformed header returns `401` with
`{"error":"Access token required"}`. An invalid or expired token returns `401`
with `{"error":"Invalid or expired token"}`. The profile response includes only
the user's ID, email, and account creation time.

## Stage 4: Reusable protection and logout

The profile and dashboard routes share a FastAPI dependency that parses the
Bearer header and verifies the token with Supabase before either route runs:

```powershell
curl.exe -i http://127.0.0.1:8000/protected/dashboard `
  -H "Authorization: Bearer paste-your-access-token-here"
```

Log out by sending the same access token to the protected logout route:

```powershell
curl.exe -i -X POST http://127.0.0.1:8000/auth/logout `
  -H "Authorization: Bearer paste-your-access-token-here"
```

Successful logout returns `204` with no response body. Supabase revokes the
session's refresh tokens; an already-issued access token may remain valid until
its expiry because JWT access tokens cannot be revoked immediately.

## Stage 5: Swagger UI bearer authorization

Open <http://127.0.0.1:8000/docs>. Protected routes show a lock icon, and the
**Authorize** button lets you enter a Supabase access token. Paste only the
token value (not the `Bearer ` prefix), authorize, then use **Try it out** on
`/protected/profile` or `/protected/dashboard`.

The same HTTP Bearer security scheme is declared in OpenAPI for the profile,
dashboard, and logout routes. Requests without a token still receive the API's
`401` JSON error.

![Swagger UI showing the API routes and protected-route lock icons](./docs/swagger-ui.png)
