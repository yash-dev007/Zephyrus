# Start Zephyrus only after the local coding image passes the tool checks.
$ErrorActionPreference = 'Stop'
$image = 'zephyrus-agent:1.0'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $python = (Resolve-Path 'venv/Scripts/python.exe').Path
    $engine = docker info --format '{{.OSType}}'
    if ($LASTEXITCODE -ne 0 -or $engine -ne 'linux') {
        throw 'Start Docker Desktop in Linux container mode.'
    }
    $existing = docker image ls --quiet $image
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect local Docker images.' }
    if (-not $existing) {
        # Send only the Dockerfile. The checkout contains private application data.
        Get-Content -Raw Dockerfile.agent | docker build -t $image -
        if ($LASTEXITCODE -ne 0) { throw 'Agent image build failed.' }
    }
    & $python -m scripts.check_agent_docker $image
    if ($LASTEXITCODE -ne 0) { throw 'Agent container verification failed.' }
    $previous = $env:ZEPHYRUS_AGENT_CONTAINER_IMAGE
    try {
        $env:ZEPHYRUS_AGENT_CONTAINER_IMAGE = $image
        & $python -m uvicorn app:app --host 127.0.0.1 --port 7000
        if ($LASTEXITCODE -ne 0) { throw 'Uvicorn exited with an error.' }
    } finally {
        $env:ZEPHYRUS_AGENT_CONTAINER_IMAGE = $previous
    }
} finally {
    Pop-Location
}
