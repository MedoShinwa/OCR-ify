<#
.SYNOPSIS
  Build the portable Windows bundle of OCR-ify (no installation, no admin rights needed).

.DESCRIPTION
  Layout of the result (build\OCR-ify):
      OCR-ify.exe            launcher (starts python\pythonw.exe -m ocrify, no console)
      OCR-ify-console.bat    same, with a console window for troubleshooting
      python\                embeddable CPython + all dependencies (CPU PyTorch, Docling, ...)
      app\ocrify\            the application code
      data\                  created at runtime: models, caches, settings, logs
  Then zips it into dist\OCR-ify-<version>-win64-portable.zip.

  Runs on GitHub Actions (windows-latest) and on any Windows 10/11 x64 PC with PowerShell 7
  or Windows PowerShell 5.1.

.EXAMPLE
  pwsh packaging/windows/build_portable.ps1
  pwsh packaging/windows/build_portable.ps1 -LlamaDir llama-bin -GgufDir gguf   # add llama.cpp + its model
  pwsh packaging/windows/build_portable.ps1 -BundleModels     # also include the PyTorch models (~1.5 GB)
#>
param(
    [string]$PythonVersion = "3.12.10",
    [string]$Version = "",
    [string]$LlamaDir = "",       # folder with llama-server.exe + DLLs (Vulkan build with Granite Docling V2)
    [string]$GgufDir = "",        # folder with the Granite Docling V2 500M *.gguf files
    [switch]$BundleModels         # PyTorch/Docling models for the PyTorch and Fast engines
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is much faster without the progress bar

$root   = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$build  = Join-Path $root "build"
$bundle = Join-Path $build "OCR-ify"
$py     = Join-Path $bundle "python"
$dist   = Join-Path $root "dist"

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)" } }
# App-local copy of the Visual C++ runtime, so PCs without the "Microsoft Visual C++
# Redistributable" installed can still run PyTorch and llama-server.
function Copy-VcRuntime($dest) {
    foreach ($dll in "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll",
                     "vcruntime140_1.dll", "concrt140.dll", "vcomp140.dll") {
        $src = Join-Path $env:WINDIR "System32\$dll"
        $dst = Join-Path $dest $dll
        if ((Test-Path $src) -and -not (Test-Path $dst)) { Copy-Item $src $dst }
    }
}

if (-not $Version) {
    $init = Get-Content (Join-Path $root "ocrify\__init__.py") -Raw
    $Version = [regex]::Match($init, '__version__\s*=\s*"([^"]+)"').Groups[1].Value
}
Write-Host "Building OCR-ify $Version with Python $PythonVersion (bundle models: $BundleModels)"

Step "Cleaning build folders"
Remove-Item $build -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $py, $dist | Out-Null

Step "Downloading embeddable Python $PythonVersion"
$zip = Join-Path $build "python-embed.zip"
Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" -OutFile $zip
Expand-Archive $zip -DestinationPath $py
Remove-Item $zip
$short = ($PythonVersion.Split(".")[0..1] -join "")
# Enable site-packages and make the app folder importable.
Set-Content -Path (Join-Path $py "python$short._pth") -Encoding ascii -Value @(
    "python$short.zip", ".", "Lib\site-packages", "..\app", "import site")

Step "Installing pip"
Invoke-WebRequest "https://bootstrap.pypa.io/get-pip.py" -OutFile (Join-Path $build "get-pip.py")
& "$py\python.exe" (Join-Path $build "get-pip.py") --no-warn-script-location
Check "get-pip"

Step "Installing dependencies (CPU PyTorch, Docling, ...)"
& "$py\python.exe" -m pip install --no-warn-script-location --no-cache-dir --prefer-binary `
    -r (Join-Path $root "requirements.txt")
Check "pip install"

Step "Adding the Visual C++ runtime next to python.exe (PyTorch needs it)"
Copy-VcRuntime $py

if ($LlamaDir) {
    Step "Adding llama.cpp (llama-server with Vulkan) from $LlamaDir"
    $llamaDst = Join-Path $bundle "llama"
    New-Item -ItemType Directory -Force -Path $llamaDst | Out-Null
    Copy-Item (Join-Path $LlamaDir "*") $llamaDst -Recurse -Force
    if (-not (Test-Path (Join-Path $llamaDst "llama-server.exe"))) { throw "llama-server.exe not found in $LlamaDir" }
    Copy-VcRuntime $llamaDst
}
if ($GgufDir) {
    Step "Adding the Granite Docling V2 500M GGUF files from $GgufDir"
    $ggufDst = Join-Path $bundle "models\gguf"
    New-Item -ItemType Directory -Force -Path $ggufDst | Out-Null
    Copy-Item (Join-Path $GgufDir "*.gguf"), (Join-Path $GgufDir "*.txt") $ggufDst -ErrorAction SilentlyContinue
    if (-not (Get-ChildItem $ggufDst -Filter "*mmproj*.gguf")) { throw "No mmproj GGUF found in $GgufDir" }
}

Step "Copying the application"
New-Item -ItemType Directory -Force -Path (Join-Path $bundle "app") | Out-Null
Copy-Item (Join-Path $root "ocrify") (Join-Path $bundle "app\ocrify") -Recurse
Get-ChildItem (Join-Path $bundle "app") -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
Copy-Item (Join-Path $root "README.md"), (Join-Path $root "LICENSE") $bundle
Copy-Item (Join-Path $PSScriptRoot "OCR-ify-console.bat") $bundle

Step "Compiling the OCR-ify.exe launcher"
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { throw "C# compiler not found at $csc (.NET Framework 4.x is part of Windows)" }
& $csc /nologo /target:winexe /optimize+ "/win32icon:$PSScriptRoot\ocrify.ico" `
    "/out:$bundle\OCR-ify.exe" /reference:System.Windows.Forms.dll "$PSScriptRoot\launcher\OCR-ify.cs"
Check "launcher build"

Step "Self-test (imports everything and renders a sample A4 PDF, no models needed)"
& "$py\python.exe" -m ocrify selftest
Check "self-test"

if ($BundleModels) {
    Step "Downloading the PyTorch models into the bundle (Granite Docling V2 500M + fast-engine models)"
    & "$py\python.exe" -m ocrify download-models --vlm --fast
    Check "model download"
}

Step "Pre-compiling Python files (faster first start)"
& "$py\python.exe" -m compileall -q -j 0 (Join-Path $bundle "app") | Out-Null

Step "Cleaning up"
$data = Join-Path $bundle "data"
foreach ($item in "selftest", "logs", "jobs", "settings.json", "docling-cache") {
    Remove-Item (Join-Path $data $item) -Recurse -Force -ErrorAction SilentlyContinue
}
if (-not $BundleModels) {
    Remove-Item (Join-Path $data "models"), (Join-Path $data "hf-cache") -Recurse -Force -ErrorAction SilentlyContinue
}
Remove-Item (Join-Path $py "Scripts") -Recurse -Force -ErrorAction SilentlyContinue

Step "Creating the zip"
$suffix = if ($BundleModels) { "win64-portable-full" } else { "win64-portable" }
$zipOut = Join-Path $dist "OCR-ify-$Version-$suffix.zip"
Remove-Item $zipOut -ErrorAction SilentlyContinue
$sevenZip = Get-Command 7z -ErrorAction SilentlyContinue
if ($sevenZip) {
    Push-Location $build
    & 7z a -tzip -mx=5 -bso0 -bsp0 $zipOut "OCR-ify"
    Check "7z"
    Pop-Location
} else {
    Compress-Archive -Path $bundle -DestinationPath $zipOut -CompressionLevel Optimal
}
$sizeMb = [math]::Round((Get-Item $zipOut).Length / 1MB)
Write-Host "`nDone: $zipOut ($sizeMb MB)" -ForegroundColor Green
if ($env:GITHUB_ENV) { "OCRIFY_VERSION=$Version" | Out-File -Append -Encoding utf8 -FilePath $env:GITHUB_ENV }
