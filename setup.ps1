param([switch]$FreshCUDA)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
function Run-Python {
    & $python @args
    if ($LASTEXITCODE -ne 0) { throw "Python command failed (exit $LASTEXITCODE)." }
}
if (Test-Path $python) {
    if ($FreshCUDA) { throw 'Existing .venv detected. Fresh installation requires a new project directory.' }
    Write-Host 'Existing environment detected; no package changes.'
} else {
    if (Test-Path '.venv') { throw 'An incomplete .venv exists. Inspect or move it before creating a new one.' }
    if (-not $FreshCUDA) { throw 'No environment. For a new Windows NVIDIA CUDA 12.8 setup run: .\setup.ps1 -FreshCUDA' }
    & py -3.11 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 venv creation failed.' }
    Run-Python -m pip install 'torch==2.8.0' 'torchaudio==2.8.0' --index-url 'https://download.pytorch.org/whl/cu128'
    Run-Python -m pip install -r requirements-win.txt -c constraints-cu128.txt
    Run-Python -m pip install -r requirements-gui.txt
}
Run-Python -m pip check
Run-Python -X utf8 .\stt_plus.py --doctor
Write-Host 'For the Qt GUI (if not installed): .\stt.cmd ui'
Write-Host 'Launch: .\stt.cmd gui'
