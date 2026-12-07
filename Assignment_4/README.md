# Assignment 4: Supabase authentication API

Stage 0 sets up a local FastAPI server and initializes the Supabase Python
client. The `.env` file contains local settings and is excluded from Git.

## Setup on Windows PowerShell

From this directory:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Edit `.env` with the Project URL and publishable (or legacy anon) key from
Supabase. Never put a secret/service-role key in this app or commit `.env`.

Install the packages and start the server:

```powershell
python -m pip install -r requirements-dev.txt
python main.py
```

Open <http://127.0.0.1:8000/docs> for Swagger UI or
<http://127.0.0.1:8000/health> for the setup check. At startup, the app checks
Supabase Auth's health endpoint before initializing the client. A failed
connection or invalid response prevents the server from starting.

Run the Stage 0 tests with:

```powershell
python -m pytest
```
