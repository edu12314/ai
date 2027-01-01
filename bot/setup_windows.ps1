<#
  setup_windows.ps1 — تجهيز وتشغيل البوت المصري محليًا على ويندوز
  الاستخدام:
      powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
      powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1 -Model qwen2.5:7b-instruct
#>
param(
    [string]$Model = "qwen2.5:3b-instruct",
    [string]$DataDir = "",
    [switch]$Run
)

# عربي صح في PowerShell
try { chcp 65001 | Out-Null } catch {}
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$ErrorActionPreference = "Continue"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
Write-Host ""
Write-Host "== تجهيز البوت المصري ==" -ForegroundColor Cyan
Write-Host "المجلد: $root"
Write-Host ""

# ١) بايثون
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Host "✗ مفيش Python متسطّب." -ForegroundColor Yellow
    Write-Host "  سطّبه بأمر واحد:"
    Write-Host "    winget install -e --id Python.Python.3.12"
    Write-Host "  أو من https://www.python.org/downloads/  (علّم على Add python.exe to PATH)"
    Write-Host "  وبعد ما تخلص اقفل PowerShell وافتحه تاني وشغّل السكربت ده."
    exit 1
}
$ver = (& python --version) 2>&1
if ("$ver" -notmatch "Python 3\.(\d+)") {
    Write-Host "✗ أمر python مش شغال صح: $ver" -ForegroundColor Yellow
    Write-Host "  غالبًا ده الـ stub بتاع Microsoft Store. سطّب Python من:"
    Write-Host "    winget install -e --id Python.Python.3.12"
    Write-Host "  أو من https://www.python.org/downloads/ (علّم على Add python.exe to PATH)"
    Write-Host "  وبعدها اقفل PowerShell وافتحه تاني."
    exit 1
}
$minor = [int]$Matches[1]
if ($minor -lt 10) {
    Write-Host "✗ نسختك $ver قديمة. البوت محتاج Python 3.10 أو أحدث." -ForegroundColor Yellow
    Write-Host "    winget install -e --id Python.Python.3.12"
    exit 1
}
Write-Host "✓ $ver"

# ٢) Ollama
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) {
    Write-Host "✗ مفيش Ollama متسطّب." -ForegroundColor Yellow
    Write-Host "  بننزّله دلوقتي لو winget موجود..."
    $wg = Get-Command winget -ErrorAction SilentlyContinue
    if ($wg) {
        winget install -e --id Ollama.Ollama --accept-source-agreements --accept-package-agreements
        Write-Host ""
        Write-Host "  لو التسطيب خلص: اقفل PowerShell وافتحه تاني، وبعدين شغّل السكربت ده مرة كمان."
    } else {
        Write-Host "  نزّله يدوي من: https://ollama.com/download  وبعدها شغّل السكربت تاني."
    }
    exit 1
}
Write-Host "✓ Ollama موجود"

# ٣) نشغّل Ollama لو مش شغال
$up = $false
try {
    Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 4 | Out-Null
    $up = $true
} catch { $up = $false }

if (-not $up) {
    Write-Host "… Ollama مش شغال، بنشغّله في الخلفية"
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        try {
            Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 3 | Out-Null
            $up = $true
            break
        } catch {}
    }
}
if ($up) { Write-Host "✓ Ollama شغال على http://localhost:11434" }
else {
    Write-Host "✗ مش قادر أشغّل Ollama. افتح تطبيق Ollama من قائمة ابدأ، وبعدين شغّل السكربت تاني." -ForegroundColor Yellow
    exit 1
}

# ٤) الموديل
$tags = (Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 10).models
$names = @()
foreach ($m in $tags) { if ($m.name) { $names += $m.name } }
if ($names -notcontains $Model) {
    Write-Host ""
    Write-Host "… بننزّل الموديل $Model (مرة واحدة، ممكن ياخد شوية على النت)"
    & ollama pull $Model
} else {
    Write-Host "✓ الموديل $Model موجود"
}

# ٥) نشغّل البوت
Write-Host ""
$botArgs = @("bot_local.py", "--model", $Model)
if ($DataDir -ne "") { $botArgs += @("--data", $DataDir) }
Write-Host "بنشغّل: python $($botArgs -join ' ')" -ForegroundColor Cyan
& python @botArgs
