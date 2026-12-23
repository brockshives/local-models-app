# Installs Local Models on this PC. Started by Install.cmd in the folder above; safe to run again (it skips what is there).
#
#   1. checks the PC: Windows, an NVIDIA graphics card, Python 3.11 or newer and Chrome (installs either with winget if missing)
#   2. makes the app its own Python environment (.venv) with Pillow, the one package it needs
#   3. downloads the model engine (llama.cpp) from its GitHub releases, checked against a recorded SHA-256
#   4. shows a window with the list of models; downloads the ticked ones from their publishers, each file checked
#   5. makes the Desktop shortcut "Local Models", runs the self-check and opens the app
#
# Everything goes into this folder (and the models folder you pick). Nothing is installed system-wide except Python,
# and only if it was missing. Switches, mostly for testing:
#   -Models "id,id"    install these models without showing the list      -ModelsDir <folder>   where model files go
#   -ShortcutDir <folder>   put the shortcut there instead of the Desktop  -NoLaunch   do not open the app at the end
#   -NoLiveCheck       do not load a model to try it at the end           -PickerOnly  show the list, print the choice, stop
param(
    [string]$Models = "",
    [string]$ModelsDir = "",
    [string]$ShortcutDir = "",
    [switch]$NoLaunch,
    [switch]$NoLiveCheck,
    [switch]$PickerOnly
)
# "Continue", not "Stop": Windows PowerShell 5.1 turns anything a program prints on its error stream into a stopping error
# when Stop is set. Every step below checks its own result instead.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$logFile = Join-Path $PSScriptRoot "install.log"

function Say([string]$text, [string]$color = "Gray") {
    Write-Host $text -ForegroundColor $color
    Add-Content -Path $logFile -Value ("{0}  {1}" -f (Get-Date -Format "HH:mm:ss"), $text) -Encoding utf8
}
function Step([string]$text) { Say ""; Say $text "Cyan" }
function Stop-Install([string]$text) {
    Say ""
    Say ("STOPPED: " + $text) "Red"
    Say "Nothing is half-installed: run Install.cmd again once that is sorted and it carries on from here."
    exit 1
}

Add-Content -Path $logFile -Value ("`r`n==== {0} ====" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss")) -Encoding utf8
Say "Local Models: installing into $root" "White"

# ---------------------------------------------------------------- 1. the PC
Step "1 of 5  Checking this PC"
if (-not [Environment]::Is64BitOperatingSystem) { Stop-Install "This needs 64-bit Windows." }
$gpuName = ""; $gpuGb = 0
try {
    $smi = (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    if ($smi) {
        $parts = $smi -split ",\s*"
        $gpuName = $parts[0]; $gpuGb = [math]::Round([double]$parts[1] / 1024, 1)
        Say ("  Graphics card: {0}, {1} GB, driver {2}" -f $gpuName, $gpuGb, $parts[2])
    }
} catch {}
if (-not $gpuGb) {
    Stop-Install "No NVIDIA graphics card was found (nvidia-smi did not answer). This app's model engine is the NVIDIA build of llama.cpp. Install or update the NVIDIA driver and run this again."
}

function Find-Python {
    $tries = @(@("py", "-3"), @("python"), @("python3"),
               @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")), @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe")),
               @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe")))
    foreach ($try in $tries) {
        try {
            $rest = @(); if ($try.Count -gt 1) { $rest = $try[1..($try.Count - 1)] }
            $version = (& $try[0] @rest -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null | Select-Object -First 1)
            if ($version -match '^(\d+)\.(\d+)$' -and ([int]$Matches[1] -eq 3) -and ([int]$Matches[2] -ge 11)) {
                $exe = (& $try[0] @rest -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
                return @{ exe = $exe; version = $version }
            }
        } catch {}
    }
    return $null
}
$python = Find-Python
if (-not $python) {
    Say "  Python 3.11 or newer was not found. Installing Python 3.13 for this user with winget (Windows' own installer)..."
    try {
        & winget install -e --id Python.Python.3.13 --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Null
    } catch { Stop-Install "Python is missing and winget could not install it ($($_.Exception.Message)). Install Python 3.13 from python.org, then run this again." }
    $python = Find-Python
    if (-not $python) { Stop-Install "Python was installed but is not found yet. Close this window, run Install.cmd again." }
}
Say ("  Python {0}: {1}" -f $python.version, $python.exe)

function Find-Chrome {
    return @((Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"), (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
             (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}
if (Find-Chrome) { Say "  Chrome: found (the browser abilities use it)" } else {
    Say "  Chrome was not found. The browser abilities need it. Installing Google Chrome with winget..."
    try { & winget install -e --id Google.Chrome --silent --accept-package-agreements --accept-source-agreements | Out-Null } catch {}
    if (Find-Chrome) { Say "  Chrome: installed" } else {
        Say "  Chrome could not be installed automatically. Everything else works; install it from google.com/chrome for the browser abilities." "Yellow"
    }
}

# ---------------------------------------------------------------- 2. the app's own Python environment
Step "2 of 5  The app's own Python environment"
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    & $python.exe -m venv (Join-Path $root ".venv")
    if (-not (Test-Path $venvPy)) { Stop-Install "The Python environment could not be made in $root\.venv." }
    Say "  Made .venv"
} else { Say "  .venv is already there" }
& $venvPy -c "import PIL" 2>$null
if ($LASTEXITCODE -ne 0) {
    Say "  Installing Pillow (pictures and screenshots) from PyPI..."
    & $venvPy -m pip install --disable-pip-version-check --quiet "pillow>=10"
    if ($LASTEXITCODE -ne 0) { Stop-Install "Pillow could not be installed (pip said so above). Check the internet connection and run this again." }
}
Say ("  Pillow " + (& $venvPy -c "import PIL; print(PIL.__version__)"))

# ---------------------------------------------------------------- 3. the model engine
if (-not $PickerOnly) {
    Step "3 of 5  The model engine"
    & $venvPy (Join-Path $PSScriptRoot "fetch.py") engine
    if ($LASTEXITCODE -ne 0) { Stop-Install "The model engine could not be installed (the reason is above)." }
}

# ---------------------------------------------------------------- 4. the models
Step "4 of 5  Models"
$defaultDir = Join-Path $root "models"
try { $saved = (Get-Content (Join-Path $root "local.json") -Raw -ErrorAction Stop | ConvertFrom-Json).model_folders; if ($saved) { $defaultDir = $saved[0] } } catch {}
if (-not $ModelsDir) { $ModelsDir = $defaultDir }

function Get-ModelList([string]$dir) {
    $json = (& $venvPy (Join-Path $PSScriptRoot "fetch.py") list --to $dir | Select-Object -Last 1)
    return ($json | ConvertFrom-Json)
}

function Show-Picker([string]$dir) {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()
    $form = New-Object System.Windows.Forms.Form
    $form.Text = "Local Models: choose models"
    $form.StartPosition = "CenterScreen"; $form.ClientSize = New-Object System.Drawing.Size(900, 560)
    $form.FormBorderStyle = "FixedDialog"; $form.MaximizeBox = $false; $form.MinimizeBox = $false
    $form.Font = New-Object System.Drawing.Font("Segoe UI", 9.5)

    $head = New-Object System.Windows.Forms.Label
    $head.Location = New-Object System.Drawing.Point(16, 12); $head.Size = New-Object System.Drawing.Size(868, 40)
    $head.Text = "Tick the models to download. Your graphics card: $gpuName, $gpuGb GB.`nYou can run this installer again later to add more. Any other .gguf model file you put in the models folder shows up in the app by itself."
    $form.Controls.Add($head)

    $list = New-Object System.Windows.Forms.ListView
    $list.Location = New-Object System.Drawing.Point(16, 58); $list.Size = New-Object System.Drawing.Size(868, 356)
    $list.View = "Details"; $list.CheckBoxes = $true; $list.FullRowSelect = $true; $list.HeaderStyle = "Nonclickable"; $list.ShowItemToolTips = $true
    [void]$list.Columns.Add("Model", 326); [void]$list.Columns.Add("Kind", 104); [void]$list.Columns.Add("Download", 76, "Right")
    [void]$list.Columns.Add("Needs", 70, "Right"); [void]$list.Columns.Add("On your card", 140); [void]$list.Columns.Add("Now", 126)
    $form.Controls.Add($list)

    $note = New-Object System.Windows.Forms.Label
    $note.Location = New-Object System.Drawing.Point(16, 420); $note.Size = New-Object System.Drawing.Size(868, 36)
    $note.ForeColor = [System.Drawing.Color]::DimGray
    $note.Text = "UNCENSORED = refusals removed by a third party (not the original maker). ""Needs"" is graphics memory with the model loaded, measured on an RTX 5090 (a * would mean estimated). A model too big for the card still runs, but many times slower."
    $form.Controls.Add($note)

    $folderLabel = New-Object System.Windows.Forms.Label
    $folderLabel.Location = New-Object System.Drawing.Point(16, 466); $folderLabel.Size = New-Object System.Drawing.Size(100, 22); $folderLabel.Text = "Models folder:"
    $form.Controls.Add($folderLabel)
    $folderBox = New-Object System.Windows.Forms.TextBox
    $folderBox.Location = New-Object System.Drawing.Point(118, 463); $folderBox.Size = New-Object System.Drawing.Size(660, 24); $folderBox.Text = $dir
    $form.Controls.Add($folderBox)
    $browse = New-Object System.Windows.Forms.Button
    $browse.Location = New-Object System.Drawing.Point(786, 461); $browse.Size = New-Object System.Drawing.Size(98, 28); $browse.Text = "Change..."
    $form.Controls.Add($browse)

    $total = New-Object System.Windows.Forms.Label
    $total.Location = New-Object System.Drawing.Point(16, 508); $total.Size = New-Object System.Drawing.Size(560, 40)
    $form.Controls.Add($total)
    $ok = New-Object System.Windows.Forms.Button
    $ok.Location = New-Object System.Drawing.Point(652, 512); $ok.Size = New-Object System.Drawing.Size(124, 34); $ok.Text = "Install"
    $form.Controls.Add($ok); $form.AcceptButton = $ok
    $cancel = New-Object System.Windows.Forms.Button
    $cancel.Location = New-Object System.Drawing.Point(786, 512); $cancel.Size = New-Object System.Drawing.Size(98, 34); $cancel.Text = "Cancel"
    $cancel.DialogResult = "Cancel"; $form.Controls.Add($cancel); $form.CancelButton = $cancel

    $fill = {
        $list.Items.Clear()
        $listed = Get-ModelList $folderBox.Text
        $rows = $listed.models
        $best = $null      # the one suggestion: the first in the list's own order that fits this card with a little room over
        foreach ($id in $listed.suggest) { $row = $rows | Where-Object { $_.id -eq $id }; if ($row -and ($row.needs_gb + 1.0) -le $gpuGb) { $best = $id; break } }
        foreach ($row in $rows) {
            $item = New-Object System.Windows.Forms.ListViewItem($row.label)
            $item.Tag = $row
            [void]$item.SubItems.Add($(if ($row.kind -eq "uncensored") { "UNCENSORED" } else { "stock" }))
            [void]$item.SubItems.Add(("{0:N1} GB" -f $row.download_gb))
            [void]$item.SubItems.Add(("{0:N1} GB{1}" -f $row.needs_gb, $(if ($row.measured) { "" } else { " *" })))
            $fits = ($row.needs_gb + 1.0) -le $gpuGb
            [void]$item.SubItems.Add($(if (-not $fits) { "too big: runs slowly" } elseif ($row.id -eq $best) { "fits - suggested" } else { "fits" }))
            [void]$item.SubItems.Add($(if ($row.state -eq "installed") { "installed" } elseif ($row.state -eq "partly") { "partly downloaded" } else { "" }))
            $item.ToolTipText = $row.note + $(if ($row.reads_images) { " Reads images." } else { " Text only." })
            if (-not $fits) { $item.ForeColor = [System.Drawing.Color]::Gray }
            if ($row.state -ne "no") { $item.Checked = $true }
            [void]$list.Items.Add($item)
        }
        if (-not ($rows | Where-Object { $_.state -ne "no" })) {      # nothing here yet: the suggestion is ticked (the smallest when nothing fits)
            $tick = $list.Items[0]
            foreach ($item in $list.Items) { if ($item.Tag.id -eq $best) { $tick = $item } }
            $tick.Checked = $true
        }
    }
    $sum = {
        $bytes = 0.0; $count = 0
        foreach ($item in $list.Items) { if ($item.Checked) { $count++; if ($item.Tag.state -ne "installed") { $bytes += $item.Tag.download_gb } } }
        $free = 0
        try {
            $probe = $folderBox.Text; while ($probe -and -not (Test-Path $probe)) { $probe = Split-Path -Parent $probe }
            $free = [math]::Round((New-Object System.IO.DriveInfo ([System.IO.Path]::GetPathRoot((Resolve-Path $probe).Path))).AvailableFreeSpace / 1e9, 0)
        } catch {}
        $total.Text = ("{0} model(s) ticked. To download: {1:N1} GB. Free on that drive: {2:N0} GB." -f $count, $bytes, $free)
        $total.ForeColor = $(if ($bytes + 2 -gt $free) { [System.Drawing.Color]::Firebrick } else { [System.Drawing.Color]::Black })
        $ok.Enabled = ($count -gt 0) -and ($bytes + 2 -le $free)
    }
    $list.Add_ItemChecked({ & $sum })
    $browse.Add_Click({
        $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
        $dialog.Description = "Where the model files go (they are big: pick a drive with room)"
        if ($dialog.ShowDialog() -eq "OK") { $folderBox.Text = $dialog.SelectedPath; & $fill; & $sum }
    })
    $folderBox.Add_Leave({ & $fill; & $sum })
    $ok.Add_Click({ $form.DialogResult = "OK"; $form.Close() })
    & $fill; & $sum
    $form.TopMost = $true
    $result = $form.ShowDialog()
    if ($result -ne "OK") { return $null }
    $ids = @(); foreach ($item in $list.Items) { if ($item.Checked) { $ids += $item.Tag.id } }
    return @{ ids = $ids; dir = $folderBox.Text }
}

if ($Models) {
    $chosen = @{ ids = @($Models -split "[,\s]+" | Where-Object { $_ }); dir = $ModelsDir }
} else {
    Say "  A window with the list of models has opened. Tick what you want and press Install."
    $chosen = Show-Picker $ModelsDir
    if (-not $chosen) { Stop-Install "No models were chosen (the list was closed). The app needs at least one model." }
}
$ModelsDir = $chosen.dir
Say ("  Chosen: " + ($chosen.ids -join ", "))
Say ("  Models folder: " + $ModelsDir)
if ($PickerOnly) { exit 0 }
$ModelsDir = [System.IO.Path]::GetFullPath($ModelsDir).TrimEnd("\")
if ($ModelsDir -ne (Join-Path $root "models")) {
    # ASCII with \u escapes, so the file reads the same whatever wrote it; the app reads this to know where the models are
    [System.IO.File]::WriteAllText((Join-Path $root "local.json"), (@{ model_folders = @($ModelsDir) } | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))
    Say "  Wrote local.json (the app looks for models there)"
} elseif (Test-Path (Join-Path $root "local.json")) {
    Remove-Item (Join-Path $root "local.json") -Confirm:$false
}
& $venvPy (Join-Path $PSScriptRoot "fetch.py") models @($chosen.ids) --to $ModelsDir
if ($LASTEXITCODE -ne 0) { Stop-Install "Not every model was installed (the reason is above). Models that finished are kept." }

# ---------------------------------------------------------------- 5. shortcut, self-check, open
Step "5 of 5  Shortcut and self-check"
if (-not $ShortcutDir) { $ShortcutDir = [Environment]::GetFolderPath("Desktop") }
New-Item -ItemType Directory -Force $ShortcutDir | Out-Null
$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $ShortcutDir "Local Models.lnk"))
$link.TargetPath = (Join-Path $root ".venv\Scripts\pythonw.exe")
$link.Arguments = '"' + (Join-Path $root "Local Models.pyw") + '"'
$link.WorkingDirectory = $root
$link.Description = "Local Models: chat with and test the AI models on this PC"
$link.IconLocation = "$env:SystemRoot\System32\imageres.dll,104"
$link.Save()
Say ("  Shortcut: " + (Join-Path $ShortcutDir "Local Models.lnk"))

$checkArgs = @((Join-Path $PSScriptRoot "check.py"))
if (-not $NoLiveCheck) { $checkArgs += "live" }
& $venvPy @checkArgs 2>&1 | ForEach-Object { Say ("  " + $_) }
$checked = $LASTEXITCODE
if ($checked -ne 0) {
    Say ""
    Say "Installed, but the self-check found something (the FAIL lines above say what). The app may still work; setup\install.log has this whole run." "Yellow"
    exit 2
}
Say ""
Say "Done. Open the app any time with the ""Local Models"" shortcut." "Green"
if (-not $NoLaunch) {
    Start-Process -FilePath (Join-Path $root ".venv\Scripts\pythonw.exe") -ArgumentList ('"' + (Join-Path $root "Local Models.pyw") + '"') -WorkingDirectory $root
    Say "The app is opening."
}
exit 0
