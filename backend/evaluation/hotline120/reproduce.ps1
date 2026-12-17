param(
    [ValidateSet("Verify","Hash","Bge","Smoke","Stage","Live")][string]$Mode = "Verify",
    [string]$ModelDir = "",
    [ValidatePattern("^llm-[a-zA-Z0-9_-]{1,60}$")][string]$RunName = "llm-replay"
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "../../..")).Path
$oldPythonPath = $env:PYTHONPATH
$oldUtf8 = $env:PYTHONUTF8
$env:PYTHONUTF8 = "1"
$compose = @("compose","--env-file",".env.local","-f","docker-compose.yml","-f","compose.hotline.yml",
             "run","--rm","--no-deps","-T","--pull","never",
             "-v","./backend/scripts:/app/scripts:ro",
             "-v","./backend/evaluation/hotline120:/app/evaluation/hotline120","backend","python","-m")

function Invoke-HotlineModule {
    param([string[]]$ModuleArgs)
    Push-Location -LiteralPath (Join-Path $root "backend")
    try {
        python -B -m @ModuleArgs
        if ($LASTEXITCODE -ne 0) { throw "Python failed: $ModuleArgs" }
    } finally { Pop-Location }
}

function Invoke-HotlineContainer {
    param([string[]]$ModuleArgs)
    docker @compose @ModuleArgs
    if ($LASTEXITCODE -ne 0) { throw "Container failed: $ModuleArgs" }
}

Push-Location -LiteralPath $root
try {
    Invoke-HotlineModule @("scripts.hotline120_data","verify")
    if ($Mode -eq "Stage") {
        $password = (Get-Content -LiteralPath "data/demo-accounts.json" -Raw -Encoding UTF8 | ConvertFrom-Json).policy_admin
        if (-not $password) { throw "Local policy_admin demo account is required" }
        $password | docker @compose scripts.hotline120_run stage
        if ($LASTEXITCODE -ne 0) { throw "Intake failed" }
        return
    }
    if ($Mode -eq "Smoke") {
        Invoke-HotlineContainer @("scripts.hotline120_smoke")
        return
    }
    if ($Mode -eq "Verify") {
        Invoke-HotlineModule @("scripts.hotline120_score")
        Invoke-HotlineModule @("scripts.hotline120_view")
        Invoke-HotlineModule @("scripts.hotline120_score","--bge")
        Invoke-HotlineModule @("scripts.hotline120_view","--bge")
        if (Test-Path -LiteralPath "$PSScriptRoot/results/llm/predictions.jsonl") {
            Invoke-HotlineModule @("scripts.hotline120_llm_report")
        }
        return
    }
    if ($Mode -eq "Live") {
        if (-not $ModelDir) { throw "Supply -ModelDir for live query encoding" }
        $folder = (Resolve-Path -LiteralPath $ModelDir).Path
        if (-not (Test-Path -LiteralPath "$PSScriptRoot/.cache/bge.npz")) { throw "First prepare Bge" }
        if (-not (Test-Path -LiteralPath "dist/hotline-linux-encoder/onnxruntime")) { throw "Install Linux encoder" }
        $compose = $compose[0..($compose.Length - 4)] + @(
            "-v","./backend/app:/app/app:ro",
            "-v","./dist/hotline-linux-encoder:/opt/hotline-encoder:ro",
            "-v","${folder}:/opt/bge-small:ro","-e","PYTHONPATH=/opt/hotline-encoder:/app",
            "backend","python","-m")
        Invoke-HotlineContainer @("scripts.hotline120_llm","--run-name",$RunName)
        Invoke-HotlineModule @("scripts.hotline120_llm_report","--output","$PSScriptRoot/results/$RunName")
        return
    }
    $flags = @()
    if ($Mode -eq "Bge") {
        $flags = @("--bge")
        if ($ModelDir) {
            $folder = (Resolve-Path -LiteralPath $ModelDir).Path
            $localDeps = Join-Path $root "dist/hotline-model-libs"
            if (Test-Path -LiteralPath $localDeps) { $env:PYTHONPATH = "$localDeps;$env:PYTHONPATH" }
            Invoke-HotlineContainer @("scripts.hotline120_bge","inputs")
            Invoke-HotlineModule @("scripts.hotline120_bge","encode","--model-dir",$folder)
        } elseif (-not (Test-Path -LiteralPath "$PSScriptRoot/.cache/bge.npz")) {
            throw "Supply -ModelDir for the first BGE run"
        }
    }
    Invoke-HotlineContainer (@("scripts.hotline120_run","prepare") + $flags)
    Invoke-HotlineContainer (@("scripts.hotline120_run","run") + $flags)
    Invoke-HotlineModule (@("scripts.hotline120_score") + $flags)
    Invoke-HotlineModule (@("scripts.hotline120_view") + $flags)
} finally {
    $env:PYTHONUTF8 = $oldUtf8
    $env:PYTHONPATH = $oldPythonPath
    Pop-Location
}
