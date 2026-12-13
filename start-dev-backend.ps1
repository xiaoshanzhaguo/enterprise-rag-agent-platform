# Start the local PostgreSQL + Milvus Lite fixture backend.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$backendUrl = 'http://127.0.0.1:8000'

function Test-LocalPort([int]$Port) {
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $client.Connect([Net.IPAddress]::Loopback, $Port)
        return $true
    } catch [Net.Sockets.SocketException] {
        return $false
    } finally {
        $client.Dispose()
    }
}

$mutex = [Threading.Mutex]::new($false, 'Local\EnterpriseRagDevBackend8000')
$ownsMutex = $false
try {
    try {
        $ownsMutex = $mutex.WaitOne(0)
    } catch [Threading.AbandonedMutexException] {
        $ownsMutex = $true
    }
    if (-not $ownsMutex) {
        Write-Host "The dev launcher is already running. API docs: $backendUrl/docs"
        return
    }

    if (Test-LocalPort 8000) {
        $running = try {
            Invoke-RestMethod "$backendUrl/phase1c/model_mode" -TimeoutSec 3
        } catch {
            $null
        }
        if ($running -and $running.PSObject.Properties['mode'] -and $running.mode -eq 'fixture') {
            Write-Host "A fixture backend is already running. API docs: $backendUrl/docs"
            return
        }
        throw 'Port 8000 is in use. Stop the process listening on that port before starting the dev backend.'
    }

    $local = Join-Path $PSScriptRoot 'eval\local'
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    $postgres = Join-Path $local 'pg16-sandbox'
    $profileDir = Join-Path $local 'phase1c-final-browser'
    $urlFile = Join-Path $profileDir 'browser.url'
    $milvus = Join-Path $profileDir 'browser.db'
    $migrationDeps = Join-Path $local 'migration-deps'
    $milvusDeps = Join-Path $local 'milvus-phase1c-deps'
    foreach ($path in $python, $urlFile, $milvus, $migrationDeps, $milvusDeps) {
        if (-not (Test-Path -LiteralPath $path)) {
            throw "Missing local dev setup: $path. See docs/phase1-dev.md."
        }
    }
    $postgresUrl = [IO.File]::ReadAllText($urlFile).Trim()
    $connection = $null
    if (-not [Uri]::TryCreate($postgresUrl, [UriKind]::Absolute, [ref]$connection) -or
        $connection.Scheme -ne 'postgresql+asyncpg' -or
        $connection.Host -notin '127.0.0.1', 'localhost' -or
        $connection.Port -ne 15432 -or
        $connection.AbsolutePath -notlike '/rag_migration_browser_*') {
        throw 'browser.url must point to the local browser fixture database on PostgreSQL port 15432.'
    }

    if (-not (Test-LocalPort 15432)) {
        $pgCtl = Join-Path $postgres 'runtime\bin\pg_ctl.exe'
        $pgData = Join-Path $postgres 'cluster'
        $pgLog = Join-Path $postgres 'dev-backend-pg.log'
        if (-not (Test-Path -LiteralPath $pgCtl -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $pgData 'PG_VERSION') -PathType Leaf)) {
            throw 'PostgreSQL is unavailable on port 15432 and the local PostgreSQL cluster is missing.'
        }
        Write-Host 'Starting the local PostgreSQL cluster on port 15432 ...'
        & $pgCtl start -D $pgData -l $pgLog -o '-h 127.0.0.1 -p 15432' -w -t 30
        if ($LASTEXITCODE -ne 0) {
            throw "PostgreSQL startup failed. See $pgLog."
        }
    }

    $settings = @{
        PYTHONPATH = "$migrationDeps;$milvusDeps"
        RAG_MIGRATION_PG_URL = $postgresUrl
        RAG_PHASE1C_MODEL_MODE = 'fixture'
        RAG_PHASE1C_MILVUS_URI = $milvus
        RAG_PHASE1C_MILVUS_DATABASE = 'default'
        RAG_PHASE1C_MILVUS_COLLECTION = 'rag_migration_final_browser'
        RAG_PHASE1C_RETRIEVAL_MODE = 'vector'
        USE_TORCH = '0'
        USE_TF = '0'
    }
    $previous = @{}
    Push-Location -LiteralPath $PSScriptRoot
    try {
        foreach ($name in $settings.Keys) {
            $previous[$name] = [Environment]::GetEnvironmentVariable($name)
            [Environment]::SetEnvironmentVariable($name, $settings[$name])
        }
        & $python -m alembic current
        if ($LASTEXITCODE -ne 0) {
            throw 'Cannot verify the PostgreSQL fixture database connection. See the error above.'
        }

        & $python -m uvicorn backend.dev_app:create_app --factory --host 127.0.0.1 --port 8000
        if ($LASTEXITCODE -ne 0) {
            throw "Uvicorn exited with code $LASTEXITCODE. See the error above."
        }
    } finally {
        foreach ($name in $previous.Keys) {
            [Environment]::SetEnvironmentVariable($name, $previous[$name])
        }
        Pop-Location
    }
} finally {
    if ($ownsMutex) {
        $mutex.ReleaseMutex()
    }
    $mutex.Dispose()
}
