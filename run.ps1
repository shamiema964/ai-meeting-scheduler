Set-Location $PSScriptRoot
if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env"; Write-Host "Created .env - fill ANTHROPIC_API_KEY first!" -ForegroundColor Yellow; exit }
if (-not (Test-Path "credentials.json")) { Write-Host "credentials.json (Google OAuth) missing - see README step 2" -ForegroundColor Yellow; exit }
if (-not (Test-Path "token.json")) { & .\.venv\Scripts\python.exe google_auth.py }
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000