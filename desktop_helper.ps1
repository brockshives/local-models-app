# The hands and eyes for "Mouse and keyboard" in the Local Models app. Started by desktop.py and kept running;
# it reads one JSON command per line and answers with one JSON line. It lists windows, reads what is in a window
# through Windows' own accessibility list (UI Automation: every button, box, link and menu item with its name and
# place on screen), brings a window to the front, clicks, types, presses keys, and takes a picture of a window.
# It only ever does what desktop.py tells it. Nothing here talks to the network.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing, System.Windows.Forms
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class Native {
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, int data, UIntPtr extra);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr window, int command);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr window);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr window, out RECT rect);
  [DllImport("user32.dll")] public static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr extra);
  public delegate bool EnumProc(IntPtr window, IntPtr extra);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc callback, IntPtr extra);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr window, System.Text.StringBuilder text, int max);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr window, System.Text.StringBuilder text, int max);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
  // Dialogs (Open, Save As, a folder chooser): Windows lists these under the program that opened them, not as
  // windows of their own, so they are looked for separately.
  public static System.Collections.Generic.List<IntPtr> Dialogs() {
    var found = new System.Collections.Generic.List<IntPtr>();
    EnumWindows((window, extra) => {
      if (IsWindowVisible(window)) { var name = new System.Text.StringBuilder(64); GetClassName(window, name, 64); if (name.ToString() == "#32770") found.Add(window); }
      return true; }, IntPtr.Zero);
    return found;
  }
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr window, uint message, IntPtr size, System.Text.StringBuilder text);
  // What an old-style edit box says: ask the box itself (WM_GETTEXT).
  public static string TextOf(IntPtr window) { var text = new System.Text.StringBuilder(2048); SendMessage(window, 0x000D, (IntPtr)2048, text); return text.ToString(); }
  public static string Title(IntPtr window) { var text = new System.Text.StringBuilder(300); GetWindowText(window, text, 300); return text.ToString(); }
  public static uint ProcessOf(IntPtr window) { uint process; GetWindowThreadProcessId(window, out process); return process; }
  [DllImport("user32.dll", SetLastError = true)] public static extern uint SendInput(uint count, INPUT[] inputs, int size);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort Key; public ushort Scan; public uint Flags; public uint Time; public IntPtr Extra; }
  [StructLayout(LayoutKind.Explicit, Size = 40)] public struct INPUT { [FieldOffset(0)] public uint Type; [FieldOffset(8)] public KEYBDINPUT Keyboard; }
  // Types text as the characters themselves (not key codes), so any keyboard layout and any symbol works.
  public static void TypeText(string text) {
    foreach (char c in text) {
      INPUT[] pair = new INPUT[2];
      pair[0].Type = 1; pair[0].Keyboard.Scan = c; pair[0].Keyboard.Flags = 4;
      pair[1].Type = 1; pair[1].Keyboard.Scan = c; pair[1].Keyboard.Flags = 4 | 2;
      SendInput(2, pair, Marshal.SizeOf(typeof(INPUT)));
      System.Threading.Thread.Sleep(6);
    }
  }
}
"@
# Work in real pixels, the same ones the mouse and the screen use, whatever the display scaling is.
try { [void][Native]::SetProcessDpiAwarenessContext([IntPtr](-4)) } catch { [void][Native]::SetProcessDPIAware() }
[Console]::InputEncoding = New-Object Text.UTF8Encoding $false
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$AE = [Windows.Automation.AutomationElement]
$KINDS = @{ 'Button' = 'button'; 'SplitButton' = 'button'; 'Edit' = 'text box'; 'Document' = 'text area'; 'Hyperlink' = 'link'; 'MenuItem' = 'menu item';
            'TabItem' = 'tab'; 'ListItem' = 'list item'; 'CheckBox' = 'checkbox'; 'ComboBox' = 'dropdown'; 'RadioButton' = 'radio button';
            'TreeItem' = 'tree item'; 'DataItem' = 'row'; 'Text' = 'text'; 'Image' = 'image'; 'Pane' = 'pane' }
# Old-style dialogs (Open, Save As, a folder chooser) report their buttons and boxes as plain panes; what they
# really are is in the window class.
function Kind-OfClass([string]$class) {
  if ($class -match '(?i)(^|\.)button(\.|$)') { return 'button' }
  if ($class -match '(?i)richedit|(^|\.)edit(\.|$)') { return 'text box' }
  if ($class -match '(?i)combobox') { return 'dropdown' }
  if ($class -match '(?i)(^|\.)static(\.|$)') { return 'text' }
  return $null
}

function Reply($object) { [Console]::Out.WriteLine(($object | ConvertTo-Json -Compress -Depth 6)); [Console]::Out.Flush() }

function Get-Windows {
  $list = @()
  $front = [Native]::GetForegroundWindow().ToInt64()
  foreach ($w in $AE::RootElement.FindAll([Windows.Automation.TreeScope]::Children, [Windows.Automation.Condition]::TrueCondition)) {
    try {
      $name = $w.Current.Name; $handle = $w.Current.NativeWindowHandle
      if (-not $name -or -not $handle) { continue }
      $class = $w.Current.ClassName
      if ($class -in 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'Progman', 'WorkerW') { continue }
      $process = ''
      try { $process = (Get-Process -Id $w.Current.ProcessId).ProcessName } catch { }
      $list += @{ handle = [int64]$handle; title = $name; app = $process; front = ([int64]$handle -eq $front); small = [Native]::IsIconic([IntPtr]$handle) }
    } catch { }
  }
  $have = @{}; foreach ($w in $list) { $have[$w.handle] = $true }
  foreach ($dialog in [Native]::Dialogs()) {
    $handle = $dialog.ToInt64()
    if ($have[$handle]) { continue }
    $title = [Native]::Title($dialog); if (-not $title) { continue }
    $process = ''
    try { $process = (Get-Process -Id ([Native]::ProcessOf($dialog))).ProcessName } catch { }
    $list += @{ handle = $handle; title = $title; app = $process; front = ($handle -eq $front); small = $false; dialog = $true }
  }
  return $list
}

function Get-Tree($handle, $max) {
  $window = $AE::FromHandle([IntPtr][int64]$handle)
  $types = foreach ($name in $KINDS.Keys) { New-Object Windows.Automation.PropertyCondition($AE::ControlTypeProperty, [Windows.Automation.ControlType]::$name) }
  $condition = New-Object Windows.Automation.AndCondition(
    (New-Object Windows.Automation.PropertyCondition($AE::IsOffscreenProperty, $false)),
    (New-Object Windows.Automation.OrCondition([Windows.Automation.Condition[]]$types)))
  $cache = New-Object Windows.Automation.CacheRequest
  foreach ($p in $AE::NameProperty, $AE::ControlTypeProperty, $AE::BoundingRectangleProperty, $AE::IsEnabledProperty, $AE::HelpTextProperty, $AE::ClassNameProperty, $AE::NativeWindowHandleProperty,
                  [Windows.Automation.ValuePattern]::ValueProperty, [Windows.Automation.TogglePattern]::ToggleStateProperty,
                  [Windows.Automation.SelectionItemPattern]::IsSelectedProperty) { $cache.Add($p) }
  $cache.TreeFilter = [Windows.Automation.Automation]::ControlViewCondition
  $found = $null
  $scope = $cache.Activate()
  try { $found = $window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) } finally { $scope.Dispose() }
  $items = @(); $text = @(); $seen = @{}
  foreach ($e in $found) {
    try {
      $kind = $KINDS[$e.Cached.ControlType.ProgrammaticName.Replace('ControlType.', '')]
      $old = $false
      if ($kind -eq 'pane') { $kind = Kind-OfClass ([string]$e.Cached.ClassName); if (-not $kind) { continue }; $old = $true }
      $r = $e.Cached.BoundingRectangle
      if ($r.IsEmpty -or $r.Width -lt 3 -or $r.Height -lt 3) { continue }
      $name = [string]$e.Cached.Name
      if ($kind -eq 'text' -or $kind -eq 'image') { if ($kind -eq 'text' -and $name.Trim()) { $text += $name.Trim() }; continue }
      $value = $e.GetCachedPropertyValue([Windows.Automation.ValuePattern]::ValueProperty, $true)
      if ($value -eq $AE::NotSupported) { $value = $null }
      # an old-style box gives its contents as its name; its real contents come from the box itself, and it has no label of its own
      if ($old -and $kind -eq 'text box' -and $e.Cached.NativeWindowHandle) { $value = [Native]::TextOf([IntPtr]$e.Cached.NativeWindowHandle); $name = '' }
      if (-not $name.Trim() -and $kind -notin 'text box', 'text area', 'dropdown') { $name = [string]$e.Cached.HelpText; if (-not $name.Trim()) { continue } }
      $key = "$kind|$name|$([int]$r.X),$([int]$r.Y)"
      if ($seen[$key]) { continue }; $seen[$key] = $true
      $state = @()
      $toggle = $e.GetCachedPropertyValue([Windows.Automation.TogglePattern]::ToggleStateProperty, $true)
      if ($toggle -ne $AE::NotSupported -and $null -ne $toggle) { $state += $(if ("$toggle" -eq 'On') { 'ON' } else { 'off' }) }
      $selected = $e.GetCachedPropertyValue([Windows.Automation.SelectionItemPattern]::IsSelectedProperty, $true)
      if ($selected -eq $true) { $state += 'selected' }
      if (-not $e.Cached.IsEnabled) { $state += 'greyed out' }
      $items += @{ kind = $kind; name = $name.Trim(); value = $(if ($null -ne $value) { [string]$value } else { $null }); state = ($state -join '; ')
                   x = [int]($r.X + $r.Width / 2); y = [int]($r.Y + $r.Height / 2) }
      if ($items.Count -ge $max) { break }
    } catch { }
  }
  $rect = New-Object Native+RECT
  [void][Native]::GetWindowRect([IntPtr][int64]$handle, [ref]$rect)
  return @{ title = $window.Current.Name; items = $items; total = $found.Count; text = ($text -join "`n")
            rect = @{ left = $rect.Left; top = $rect.Top; right = $rect.Right; bottom = $rect.Bottom } }
}

function Set-Front($handle) {
  $h = [IntPtr][int64]$handle
  # Already in front: leave it alone. (The Alt tap below would land on this very window and put it in menu mode,
  # which swallows the next key press.)
  if ([Native]::GetForegroundWindow() -eq $h -and -not [Native]::IsIconic($h)) { return $true }
  if ([Native]::IsIconic($h)) { [void][Native]::ShowWindow($h, 9) }
  # Windows only lets a program take the front if it "has the user's attention"; a tap of Alt grants that.
  [Native]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero); [Native]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)
  [void][Native]::SetForegroundWindow($h)
  Start-Sleep -Milliseconds 350
  return ([Native]::GetForegroundWindow() -eq $h)
}

function Click($x, $y, $how) {
  [void][Native]::SetCursorPos($x, $y); Start-Sleep -Milliseconds 90
  $down, $up = if ($how -eq 'right') { 8, 16 } else { 2, 4 }
  $times = if ($how -eq 'double') { 2 } else { 1 }
  for ($i = 0; $i -lt $times; $i++) { [Native]::mouse_event($down, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 40; [Native]::mouse_event($up, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 70 }
}

function Scroll($x, $y, $notches) { [void][Native]::SetCursorPos($x, $y); Start-Sleep -Milliseconds 60; [Native]::mouse_event(0x0800, 0, 0, [int]($notches * 120), [UIntPtr]::Zero) }

function Shot($handle, $path, $width) {
  $rect = New-Object Native+RECT
  [void][Native]::GetWindowRect([IntPtr][int64]$handle, [ref]$rect)
  $w = [Math]::Max(1, $rect.Right - $rect.Left); $h = [Math]::Max(1, $rect.Bottom - $rect.Top)
  $bitmap = New-Object Drawing.Bitmap $w, $h
  $g = [Drawing.Graphics]::FromImage($bitmap); $g.CopyFromScreen($rect.Left, $rect.Top, 0, 0, $bitmap.Size); $g.Dispose()
  $scale = [Math]::Min(1.0, $width / $w)
  $small = New-Object Drawing.Bitmap ([int]($w * $scale)), ([int]($h * $scale))
  $g = [Drawing.Graphics]::FromImage($small); $g.InterpolationMode = 'HighQualityBicubic'; $g.DrawImage($bitmap, 0, 0, $small.Width, $small.Height); $g.Dispose()
  $codec = [Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
  $quality = New-Object Drawing.Imaging.EncoderParameters 1
  $quality.Param[0] = New-Object Drawing.Imaging.EncoderParameter ([Drawing.Imaging.Encoder]::Quality), 72L
  $small.Save($path, $codec, $quality); $bitmap.Dispose(); $small.Dispose()
  return @{ left = $rect.Left; top = $rect.Top; right = $rect.Right; bottom = $rect.Bottom }
}

Reply @{ ok = $true; ready = $true }
while ($null -ne ($line = [Console]::In.ReadLine())) {
  if (-not $line.Trim()) { continue }
  try {
    $c = $line | ConvertFrom-Json
    switch ($c.do) {
      'windows' { Reply @{ ok = $true; windows = @(Get-Windows) } }
      'tree'    { Reply @{ ok = $true; tree = (Get-Tree $c.handle $c.max) } }
      'front'   { Reply @{ ok = $true; front = (Set-Front $c.handle) } }
      'click'   { Click $c.x $c.y $c.how; Reply @{ ok = $true } }
      'scroll'  { Scroll $c.x $c.y $c.notches; Reply @{ ok = $true } }
      'type'    { [Native]::TypeText([string]$c.text); Reply @{ ok = $true } }
      'keys'    { [Windows.Forms.SendKeys]::SendWait([string]$c.keys); Reply @{ ok = $true } }
      'shot'    { Reply @{ ok = $true; rect = (Shot $c.handle $c.path $c.width) } }
      'quit'    { Reply @{ ok = $true }; exit 0 }
      default   { Reply @{ ok = $false; error = "unknown command $($c.do)" } }
    }
  } catch { Reply @{ ok = $false; error = "$($_.Exception.Message)" } }
}
