param(
    [string]$Profile = 'stageguard',
    [string]$Region = 'ap-south-1',
    [int]$BackendPort = 8001,
    [int]$FrontendPort = 5174
)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$backendDir = Join-Path $root 'backend'
$frontendDir = Join-Path $root 'frontend'
$python = Join-Path $backendDir '.venv/Scripts/python.exe'
$logs = Join-Path $root '.stageguard-run'

foreach ($port in @($BackendPort, $FrontendPort)) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $port)
    try { $listener.Start() } finally { $listener.Stop() }
}

$env:AWS_PROFILE = $Profile
$env:AWS_REGION = $Region
$env:AWS_DEFAULT_REGION = $Region
$env:AWS_EC2_METADATA_DISABLED = 'true'
foreach ($key in @('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN',
                    'AWS_SECURITY_TOKEN', 'AWS_DEFAULT_PROFILE')) {
    Remove-Item "Env:$key" -ErrorAction SilentlyContinue
}
& $python -c "import boto3; s=boto3.Session(); i=s.client('sts').get_caller_identity(); assert 'assumed-role/' in i['Arn'], 'An assumed role is required'; print('AWS role verified')"
if ($LASTEXITCODE -ne 0) { throw 'AWS identity verification failed' }

New-Item -ItemType Directory -Force -Path $logs | Out-Null
$tokenFile = Join-Path $logs 'live-token.txt'
if (-not (Test-Path $tokenFile)) {
    $token = & $python -c 'import secrets; print(secrets.token_urlsafe(32))'
    [IO.File]::WriteAllText($tokenFile, $token.Trim())
}
$env:STAGEGUARD_API_TOKEN = (Get-Content -Raw $tokenFile).Trim()
if (-not $env:STAGEGUARD_API_TOKEN) { throw 'The live API token is empty' }
$env:STAGEGUARD_DEMO_MODE = 'false'
$env:PYTHONPATH = Join-Path $root 'engine'
$dbPath = (Join-Path $backendDir 'stageguard-live.db').Replace('\', '/')
$env:DATABASE_URL = "sqlite:///$dbPath"
Push-Location $backendDir
try {
    & $python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw 'Database migration failed' }
} finally { Pop-Location }

$backend = Start-Process -FilePath $python `
    -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port',"$BackendPort" `
    -WorkingDirectory $backendDir -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logs 'live-backend.out.log') `
    -RedirectStandardError (Join-Path $logs 'live-backend.err.log') -PassThru
$env:API_PROXY_TARGET = "http://127.0.0.1:$BackendPort"
$env:VITE_STAGEGUARD_DEMO_MODE = 'false'
$frontend = Start-Process -FilePath (Get-Command npm.cmd).Source `
    -ArgumentList 'run','dev','--','--host','127.0.0.1','--port',"$FrontendPort",'--strictPort' `
    -WorkingDirectory $frontendDir -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logs 'live-frontend.out.log') `
    -RedirectStandardError (Join-Path $logs 'live-frontend.err.log') -PassThru
Write-Output "Live backend launcher PID $($backend.Id), frontend launcher PID $($frontend.Id)"
Write-Output "Dashboard http://localhost:$FrontendPort and API http://localhost:$BackendPort/docs"
Write-Output "Dashboard token is stored in $tokenFile"
