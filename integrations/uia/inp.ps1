# Single consumer; durable per-ID claims prevent replay after daemon/host restart.
$mutex = [System.Threading.Mutex]::new($false, 'Global\corridor-inpd')
$locked = $false
try {
  try { $locked = $mutex.WaitOne(0) }
  catch [System.Threading.AbandonedMutexException] { $locked = $true }
  if(-not $locked){ exit }
Add-Type -AssemblyName System.Windows.Forms,UIAutomationClient,UIAutomationTypes,WindowsBase
Add-Type @"
using System; using System.Runtime.InteropServices;
public class W {
public const uint KEYEVENTF_UNICODE = 0x0004, KEYEVENTF_KEYUP = 0x0002;
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y);

[StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort vk, scan; public uint flags, time; public UIntPtr extra; }
[StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int x,y; public uint data,flags,time; public UIntPtr extra; }
[StructLayout(LayoutKind.Explicit)] public struct UNION { [FieldOffset(0)] public KEYBDINPUT key; [FieldOffset(0)] public MOUSEINPUT mouse; }
[StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public UNION data; }
[DllImport("user32.dll", SetLastError=true)] public static extern uint SendInput(uint count, INPUT[] inputs, int size);
public static void Mouse(uint flags, int data = 0) {
  INPUT input = new INPUT(); input.type=0; input.data.mouse.flags=flags; input.data.mouse.data=unchecked((uint)data);
  if(SendInput(1,new INPUT[]{input},Marshal.SizeOf(typeof(INPUT)))!=1) throw new Exception("Mouse refused");
}
public static void MouseClick() {
  INPUT down = new INPUT(); down.type=0; down.data.mouse.flags=2;
  INPUT up=down; up.data.mouse.flags=4;
  if(SendInput(2,new INPUT[]{down,up},Marshal.SizeOf(typeof(INPUT)))!=2) {
    SendInput(1,new INPUT[]{up},Marshal.SizeOf(typeof(INPUT)));
    throw new Exception("Input refused");
  }
}
public static void UnicodeText(string text) {
  text = text.Replace("\r\n", "\n").Replace("\r", "\n");
  for(int i=0; i<text.Length; i++) {
    char c = text[i];
    INPUT down = new INPUT(); down.type=1;
    // Newline and tab are navigation keys; all other UTF-16 units are literal packets.
    down.data.key.vk = (ushort)(c=='\n' ? 13 : c=='\t' ? 9 : 0);
    down.data.key.scan = down.data.key.vk==0 ? (ushort)c : (ushort)0;
    down.data.key.flags = down.data.key.vk==0 ? KEYEVENTF_UNICODE : 0u;
    INPUT up=down; up.data.key.flags |= KEYEVENTF_KEYUP;
    if(char.IsHighSurrogate(c) && i+1<text.Length && char.IsLowSurrogate(text[i+1])) {
      INPUT lowDown=down; lowDown.data.key.scan=text[++i];
      INPUT lowUp=lowDown; lowUp.data.key.flags |= KEYEVENTF_KEYUP;
      if(SendInput(4, new INPUT[]{down,lowDown,lowUp,up}, Marshal.SizeOf(typeof(INPUT)))!=4) throw new Exception("Input refused");
      continue;
    }
    if(SendInput(2, new INPUT[]{down,up}, Marshal.SizeOf(typeof(INPUT)))!=2) throw new Exception("Input refused");
  }
}
}
"@
[W]::SetProcessDPIAware() | Out-Null
# FromPoint can return a label inside a button; resolve the same actionable ancestor
# for dispatch and observation, stopping before the enclosing window.
function Resolve-ActionTarget($element){
  $original=$element
  for($i=0;$null -ne $element -and $i -lt 8;$i++){
    if($element.Current.ControlType -eq [System.Windows.Automation.ControlType]::Window){break}
    foreach($pattern in @([System.Windows.Automation.InvokePattern]::Pattern,[System.Windows.Automation.TogglePattern]::Pattern,[System.Windows.Automation.SelectionItemPattern]::Pattern)){
      $supported=$null
      if($element.TryGetCurrentPattern($pattern,[ref]$supported)){return $element}
    }
    $element=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($element)
  }
  return $original
}
function Try-Activate($x,$y){
  $e=Resolve-ActionTarget ([System.Windows.Automation.AutomationElement]::FromPoint([System.Windows.Point]::new($x,$y)))
  if(-not $e.Current.IsEnabled -or $e.Current.IsOffscreen){ throw 'Target unavailable' }
  # Only lack of support permits physical fallback. A throwing pattern is never retried.
  foreach($name in @('Invoke','Toggle','SelectionItem')){
    $pattern=switch($name){
      'Invoke'{[System.Windows.Automation.InvokePattern]::Pattern}
      'Toggle'{[System.Windows.Automation.TogglePattern]::Pattern}
      'SelectionItem'{[System.Windows.Automation.SelectionItemPattern]::Pattern}
    }
    $p=$null
    if($e.TryGetCurrentPattern($pattern,[ref]$p)){
      switch($name){ 'Invoke'{$p.Invoke()} 'Toggle'{$p.Toggle()} 'SelectionItem'{$p.Select()} }
      return $true
    }
  }
  return $false
}
function Write-Text($text){
  $e=[System.Windows.Automation.AutomationElement]::FocusedElement
  if($null -eq $e -or $e.Current.IsPassword -or -not $e.Current.IsEnabled){ throw 'No writable target' }
  $p=$null
  if($e.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$p) -and -not $p.Current.IsReadOnly){
    $replace=($p.Current.Value.Length -eq 0)
    $tp=$null
    if($e.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern,[ref]$tp)){
      $sel=@($tp.GetSelection())
      if($sel.Count -eq 1){
        $start=[System.Windows.Automation.Text.TextPatternRangeEndpoint]::Start
        $end=[System.Windows.Automation.Text.TextPatternRangeEndpoint]::End
        $replace=($sel[0].CompareEndpoints($start,$tp.DocumentRange,$start) -eq 0 -and $sel[0].CompareEndpoints($end,$tp.DocumentRange,$end) -eq 0)
      }
    }
    # Value.SetValue replaces the entire value; use it only for an empty or fully selected document.
    # Some editors (Windows 11 Notepad) expose ValuePattern but refuse SetValue:
    # an atomic refusal changed nothing, so typing via SendInput is still exactly-once.
    if($replace){
      try {
        $p.SetValue($text)
        # SetValue leaves the caret at the start in RichEdit/WinUI editors (live: the
        # next typed chunk landed BEFORE the first one). Move it to the end once.
        [System.Windows.Forms.SendKeys]::SendWait('^{END}')
        return
      } catch [System.InvalidOperationException] {}
    }
  }
  [W]::UnicodeText($text)
}

$f='C:\corridor-uia\inp.txt'; $o='C:\corridor-uia\inp.out'
New-Item -ItemType Directory -Force C:\corridor-uia | Out-Null
$nextCleanup = [DateTime]::MinValue
while($true){
  $now = [DateTime]::UtcNow
  if($now -ge $nextCleanup){
    $nextCleanup = $now.AddHours(1)
    Get-ChildItem -Path "C:\corridor-uia\*" -File -Include 'result-*.json' -ErrorAction SilentlyContinue |
      Where-Object { $_.LastWriteTimeUtc -lt $now.AddHours(-24) } |
      Remove-Item -Force -ErrorAction SilentlyContinue
  }
  if(Test-Path $f){
    $l=(Get-Content $f -Encoding UTF8 -Raw -ErrorAction SilentlyContinue); if($null -eq $l){Start-Sleep -m 100; continue}; $l=$l.Trim(); if(-not $l){ Start-Sleep -m 100; continue }
    # run only after the file is really deleted (QGA may still hold it open) -> never execute twice
    try{ Remove-Item $f -Force -ErrorAction Stop }catch{ Start-Sleep -m 150; continue }
    if(-not $l){ continue }
    try { $req = $l | ConvertFrom-Json -ErrorAction Stop } catch { continue }
    if($req.id -cnotmatch '^[a-zA-Z0-9-]{1,80}$' -or -not ($req.cmd -is [string])){ continue }
    $result = "C:\corridor-uia\result-$($req.id).json"
    if(Test-Path $result){ continue }
    # Persist BEFORE input. A crash here leaves 'started': uncertain, never replayed.
    try {
      @{id=$req.id;status='started'} | ConvertTo-Json -Compress | Set-Content $result -Encoding UTF8 -ErrorAction Stop
    } catch { continue }
    $r='completed'
    $l=$req.cmd
    try{
      $p=$l.Split(' ',2)
      switch($p[0]){
        'click'{$c=$p[1].Split(' ');if(Try-Activate ([int]$c[0]) ([int]$c[1])){break};if(-not [W]::SetCursorPos([int]$c[0],[int]$c[1])){throw 'Cursor refused'};[W]::MouseClick()}
        'dclick'{$c=$p[1].Split(' ');if(-not [W]::SetCursorPos([int]$c[0],[int]$c[1])){throw 'Cursor refused'};1..2|%{[W]::MouseClick();Start-Sleep -m 80}}
        'pointer'{
          if($p[1] -cnotmatch '^([0-9]{1,4}) ([0-9]{1,4}) (left|right|middle) ([1-3])$'){throw 'Invalid pointer'}
          $x=[int]$Matches[1];$y=[int]$Matches[2];$button=$Matches[3];$count=[int]$Matches[4]
          if(-not [W]::SetCursorPos($x,$y)){throw 'Cursor refused'}
          $down=switch($button){'left'{2}'right'{8}'middle'{32}}
          $up=$down*2
          for($i=0;$i -lt $count;$i++){try{[W]::Mouse($down)}finally{[W]::Mouse($up)};Start-Sleep -m 80}
        }
        'scroll'{
          if($p[1] -cnotmatch '^([0-9]{1,4}) ([0-9]{1,4}) (-?[0-9]{1,4}) (-?[0-9]{1,4})$'){throw 'Invalid scroll'}
          $x=[int]$Matches[1];$y=[int]$Matches[2];$dx=[int]$Matches[3];$dy=[int]$Matches[4]
          if([Math]::Abs($dx) -gt 1200 -or [Math]::Abs($dy) -gt 1200){throw 'Scroll limit'}
          if(-not [W]::SetCursorPos($x,$y)){throw 'Cursor refused'}
          # MCP dx/dy are wheel deltas: positive dy scrolls down, positive dx right.
          if($dy){[W]::Mouse(0x0800,-$dy)};if($dx){[W]::Mouse(0x1000,$dx)}
        }
        'drag'{
          if($p[1] -cnotmatch '^([0-9]{1,4}) ([0-9]{1,4}) ([0-9]{1,4}) ([0-9]{1,4})$'){throw 'Invalid drag'}
          $x1=[int]$Matches[1];$y1=[int]$Matches[2];$x2=[int]$Matches[3];$y2=[int]$Matches[4]
          if(-not [W]::SetCursorPos($x1,$y1)){throw 'Cursor refused'}
          try{
            [W]::Mouse(2)
            for($i=1;$i -le 20;$i++){
              if(-not [W]::SetCursorPos([int]($x1+($x2-$x1)*$i/20),[int]($y1+($y2-$y1)*$i/20))){throw 'Cursor refused'}
              Start-Sleep -m 10
            }
          }finally{[W]::Mouse(4)}
        }
        'text'{Write-Text $p[1]}
        # Send the complete chord once: splitting ^a or {{}/ {}} corrupts modifiers/braces.
        'keys'{[System.Windows.Forms.SendKeys]::SendWait($p[1])}
        default { throw 'unsupported input' }
      }
    }catch{
      $r='failed'
      # Content-free reason (exception type + first 120 chars of message, no input text),
      # so a refused input can be diagnosed instead of a bare "failed".
      $why=($_.Exception.GetType().Name + ': ' + $_.Exception.Message) -replace '[\r\n]+',' '
      $why=$why.Substring(0,[Math]::Min(160,$why.Length))
    }
    # QGA may still hold the 'started' file open: retry the atomic move, then overwrite in place.
    $json = @{id=$req.id;status=$r;error=$why} | ConvertTo-Json -Compress
    $why=$null
    $done = $false
    foreach($i in 1..15){
      try {
        Set-Content "$result.tmp" $json -Encoding UTF8 -ErrorAction Stop
        Move-Item "$result.tmp" $result -Force -ErrorAction Stop
        $done = $true; break
      } catch { Start-Sleep -m 200 }
    }
    if(-not $done){ try { Set-Content $result $json -Encoding UTF8 -ErrorAction Stop } catch {} }
  }
  Start-Sleep -m 150
}

} finally {
  if($locked){ $mutex.ReleaseMutex() }
  $mutex.Dispose()
}
