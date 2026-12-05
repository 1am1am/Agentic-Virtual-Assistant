<#
Dang nhap Facebook tren may Windows: lan dau, hoac khi last_status.txt bao CAN DANG NHAP LAI.
Ngoi truoc may (hoac Remote Desktop vao), chay:
  powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\login.ps1
Dang nhap trong cua so Chromium vua mo, tu giai man hinh xac minh neu co.
Script tu thoat khi thay "Dang nhap thanh cong".
#>
$ErrorActionPreference = 'Stop'
$Crawler = Split-Path -Parent $PSScriptRoot
$Repo = (Resolve-Path (Join-Path $Crawler '..\..')).Path
$Python = if ($env:CRAWLER_PYTHON) { $env:CRAWLER_PYTHON } else { Join-Path $Repo '.venv-bot\Scripts\python.exe' }
New-Item -ItemType Directory -Force -Path (Join-Path $Crawler 'output') | Out-Null

try {
    $Lock = [System.IO.File]::Open((Join-Path $Crawler 'output\.crawler.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
} catch {
    Write-Error 'Crawler dang chay. Doi no xong (xem output\_cron_logs\) roi chay lai.'
    exit 1
}

$Code = 1
try {
    $env:PYTHONUTF8 = '1'
    $Proc = Start-Process -FilePath $Python -ArgumentList ('"' + (Join-Path $Crawler 'browser_login.py') + '"') `
        -WorkingDirectory $Crawler -NoNewWindow -Wait -PassThru
    $Code = $Proc.ExitCode
} finally {
    $Lock.Dispose()
}
exit $Code
