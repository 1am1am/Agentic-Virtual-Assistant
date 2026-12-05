<#
Chay crawler mot lan tren may Windows (Task Scheduler goi file nay, xem register_task.ps1).
Chromium chay CO CUA SO trong phien dang nhap cua ban: headless bi Facebook dang xuat phien.

Chay tay:  powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\run_daily.ps1 --dry-run
Tham so them duoc chuyen thang cho run.py.
#>
param([Parameter(ValueFromRemainingArguments = $true)][string[]] $RunArgs = @())

$ErrorActionPreference = 'Stop'
$Crawler = Split-Path -Parent $PSScriptRoot
$Repo = (Resolve-Path (Join-Path $Crawler '..\..')).Path
$Python = if ($env:CRAWLER_PYTHON) { $env:CRAWLER_PYTHON } else { Join-Path $Repo '.venv-bot\Scripts\python.exe' }
$LogDir = Join-Path $Crawler 'output\_cron_logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Stamp = '{0}_{1}' -f (Get-Date -Format 'yyyy-MM-dd_HHmmss'), $PID
$Log = Join-Path $LogDir "$Stamp.log"
$ErrLog = Join-Path $LogDir "$Stamp.err.log"

# Khong cho hai lan chay chong nhau, va khong chay khi dang dang nhap (dung chung fb_profile\).
try {
    $Lock = [System.IO.File]::Open((Join-Path $Crawler 'output\.crawler.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
} catch {
    Add-Content -Path (Join-Path $LogDir 'skipped.log') -Value "$(Get-Date -Format o) dang co lan chay hoac phien dang nhap khac, bo qua"
    exit 0
}

$Status = 1
try {
    # Giu log 30 ngay
    Get-ChildItem -Path $LogDir -Filter '*.log' |
        Where-Object { $_.Name -ne 'skipped.log' -and $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
        Remove-Item -ErrorAction SilentlyContinue

    if (-not (Test-Path $Python)) { throw "Khong thay Python cua crawler: $Python (tao .venv-bot theo README)" }

    # Log ghi UTF-8 (ten trang, noi dung bai co tieng Viet)
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $Arguments = @('"' + (Join-Path $Crawler 'run.py') + '"') + ($RunArgs | ForEach-Object { '"' + $_ + '"' })
    $Proc = Start-Process -FilePath $Python -ArgumentList $Arguments -WorkingDirectory $Crawler `
        -NoNewWindow -Wait -PassThru -RedirectStandardOutput $Log -RedirectStandardError $ErrLog
    $Status = $Proc.ExitCode

    # Mot dong tom tat de xem nhanh: output\_cron_logs\last_status.txt
    $Lines = @(Get-Content -Path $Log, $ErrLog -Encoding UTF8 -ErrorAction SilentlyContinue)
    if ($Lines -match 'Phien dang nhap da het') {
        $Summary = 'CAN DANG NHAP LAI (chay deploy\login.ps1)'
    } else {
        $Index = [array]::FindLastIndex([string[]]$Lines, [Predicate[string]] { param($l) $l -match 'TONG KET' })
        $Summary = if ($Index -ge 0 -and $Index + 1 -lt $Lines.Count) { $Lines[$Index + 1] } else { 'khong thay TONG KET, xem log' }
    }
    Set-Content -Path (Join-Path $LogDir 'last_status.txt') -Encoding UTF8 `
        -Value "$(Get-Date -Format o) exit=$Status $Summary log=$Log"
    if ((Get-Item $ErrLog).Length -eq 0) { Remove-Item $ErrLog }
} catch {
    Set-Content -Path (Join-Path $LogDir 'last_status.txt') -Encoding UTF8 -Value "$(Get-Date -Format o) LOI: $_"
    $Status = 1
} finally {
    $Lock.Dispose()
}
exit $Status
