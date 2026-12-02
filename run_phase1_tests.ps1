$ErrorActionPreference = "Stop"

Write-Host "Running isolated Phase 1 tests..." -ForegroundColor Cyan
Write-Host "Test target: inspection_phase1"
Write-Host "Persistent databases are not used as test write targets."

py -m unittest discover -s inspection_phase1 -p "test_*.py" -v

if ($LASTEXITCODE -ne 0) {
    throw "Phase 1 test suite failed. Review the first failing test and its traceback."
}

Write-Host "All discovered Phase 1 tests passed." -ForegroundColor Green
