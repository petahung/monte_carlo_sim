$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

Write-Host ""
Write-Host "========================================"
Write-Host "  Monte Carlo NDX - Update All Data"
Write-Host "========================================"
Write-Host ""

$steps = @(
    @{ label = "[1/16] ^IRX 3M Treasury Rate (irx_history.csv)";     cmd = "python scripts/update_irx_data.py" },
    @{ label = "[2/16] ^VXN Nasdaq-100 Volatility (vxn_history.csv)"; cmd = "python scripts/update_vxn_data.py" },
    @{ label = "[3/16] ^SKEW CBOE SKEW Index (skew_history.csv)";   cmd = "python scripts/update_skew_data.py" },
    @{ label = "[4/16] NDX Nasdaq 100 (embed index.html)";            cmd = "python scripts/update_data.py" },
    @{ label = "[5/16] S&P500 TR  (^SP500TR)";                        cmd = 'python scripts/update_ticker_data.py --ticker ^SP500TR  --name "S&P500 TR"  --lev2-name "2x S&P500 TR"  --lev3-name "3x S&P500 TR"' },
    @{ label = "[6/16] TSLA";                                         cmd = "python scripts/update_ticker_data.py --ticker TSLA" },
    @{ label = "[7/16] NVDA";                                         cmd = "python scripts/update_ticker_data.py --ticker NVDA" },
    @{ label = "[8/16] TAIEX TR   (IR0001.TW)";                       cmd = 'python scripts/update_ticker_data.py --ticker IR0001.TW --name "TAIEX TR" --lev2-name "2x TAIEX TR" --lev3-name "3x TAIEX TR"' },
    @{ label = "[9/16] Bitcoin    (BTC-USD)";                         cmd = 'python scripts/update_ticker_data.py --ticker BTC-USD   --name "bitcoin"   --lev2-name "2x bitcoin"   --lev3-name "3x bitcoin"' },
    @{ label = "[10/16] VT";                                           cmd = "python scripts/update_ticker_data.py --ticker VT" },
    @{ label = "[11/16] 元大台50 TR (0050.TW)";                       cmd = 'python scripts/update_ticker_data.py --ticker 0050.TW --name "元大台50 TR" --lev2-name "2x 元大台50 TR" --lev3-name "3x 元大台50 TR" --total-return' },
    @{ label = "[12/16] Nikkei 225 (^N225)";                          cmd = 'python scripts/update_ticker_data.py --ticker ^N225     --name "Nikkei 225"    --lev2-name "2x Nikkei 225"    --lev3-name "3x Nikkei 225"' },
    @{ label = "[13/16] Hang Seng  (^HSI)";                           cmd = 'python scripts/update_ticker_data.py --ticker ^HSI      --name "Hang Seng"     --lev2-name "2x Hang Seng"     --lev3-name "3x Hang Seng"' },
    @{ label = "[14/16] CSI 300    (000300.SS)";                      cmd = 'python scripts/update_ticker_data.py --ticker 000300.SS --name "CSI 300"       --lev2-name "2x CSI 300"       --lev3-name "3x CSI 300"' },
    @{ label = "[15/16] DAX TR     (^GDAXI)";                         cmd = 'python scripts/update_ticker_data.py --ticker ^GDAXI    --name "DAX TR"        --lev2-name "2x DAX TR"        --lev3-name "3x DAX TR"' },
    @{ label = "[16/16] Euro Stoxx 50 (^STOXX50E)";                   cmd = 'python scripts/update_ticker_data.py --ticker ^STOXX50E --name "Euro Stoxx 50" --lev2-name "2x Euro Stoxx 50" --lev3-name "3x Euro Stoxx 50"' }
)

$failed = @()

foreach ($step in $steps) {
    Write-Host $step.label -ForegroundColor Yellow
    Write-Host ("  > " + $step.cmd) -ForegroundColor DarkGray
    try {
        Invoke-Expression $step.cmd
        if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "exit $LASTEXITCODE" }
        Write-Host "  OK`n" -ForegroundColor Green
    } catch {
        Write-Host ("  FAILED: " + $_) -ForegroundColor Red
        Write-Host ""
        $failed += $step.label
    }
}

Write-Host "========================================"
if ($failed.Count -eq 0) {
    Write-Host "All done!" -ForegroundColor Green
} else {
    Write-Host "Failed steps:" -ForegroundColor Red
    $failed | ForEach-Object { Write-Host ("  * " + $_) -ForegroundColor Red }
}
Write-Host ""

$ans = Read-Host "Git commit & push? (y/N)"
if ($ans -match '^[Yy]') {
    $today = Get-Date -Format "yyyy-MM-dd"
    git add data/ index.html
    git commit -m "chore: update all preset data to $today"
    git push origin main
    Write-Host "Pushed to GitHub Pages." -ForegroundColor Green
} else {
    Write-Host "Skipped git push." -ForegroundColor Gray
}
Write-Host ""
