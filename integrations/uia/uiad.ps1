# UIA daemon: C:\corridor-uia\req.txt -> resp.txt
$mutex = [System.Threading.Mutex]::new($false, 'Global\corridor-uiad')
$locked = $false
try {
  try { $locked = $mutex.WaitOne(0) }
  catch [System.Threading.AbandonedMutexException] { $locked = $true }
  if(-not $locked){ exit }
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase,System.Drawing,System.Windows.Forms
$d="C:\corridor-uia"; New-Item -ItemType Directory -Force $d | Out-Null
Remove-Item "$d\resp.tmp","$d\req.processing" -Force -ErrorAction SilentlyContinue
$A=[System.Windows.Automation.AutomationElement]
Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public class UiaDpi { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }'
[UiaDpi]::SetProcessDPIAware() | Out-Null
# Password descendants can expose Text/Name even when their own flag is false.
function Is-Private($element){
  for($i=0;$null -ne $element -and $i -lt 64;$i++){
    if($element.Current.IsPassword){return $true}
    if($element.Current.ControlType -eq [System.Windows.Automation.ControlType]::Window){return $false}
    $element=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($element)
  }
  return ($null -ne $element) # an unbounded/ambiguous ancestry fails closed
}
function Dump($title,$max){
  $root=$A::RootElement; $o=@()
  foreach($w in $root.FindAll("Children",[System.Windows.Automation.Condition]::TrueCondition)){
    # One window whose provider misbehaves (closing window, elevated or hung process)
    # must not turn the whole untitled dump into "ERR ...": skip just that window.
    try{
      $n=$w.Current.Name; if(-not $n){continue}
      if($title -and $n -notlike "*$title*"){continue}
      $o+="WIN|$n|$($w.Current.BoundingRectangle)"
      $i=0
      foreach($e in $w.FindAll("Descendants",[System.Windows.Automation.Condition]::TrueCondition)){
        try{
          $c=$e.Current
          if($c.Name -and $c.IsEnabled -and -not (Is-Private $e) -and -not $c.IsOffscreen){$o+="EL|$($c.Name)|$($c.BoundingRectangle)|$($c.ControlType.ProgrammaticName)";$i++;if($i -ge $max){break}}
        }catch{}
      }
    }catch{ $o+="SKIP|window" }
  }
  $o
}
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
# Fresh focused-control observation; never infer text success from a screenshot/ACK.
function Observe($request){
  $e=$A::FocusedElement
  if($null -eq $e){ throw 'No focused element' }
  $c=$e.Current
  $secret=Is-Private $e
  $value=$null; $text=$null
  if(-not $secret){
    try { $value=$e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch {}
    try { $text=$e.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(65536) } catch {}
  }
  $selectionStart=$null; $selectionEnd=$null
  if(-not $secret){
    try {
      $tp=$e.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern)
      $ranges=@($tp.GetSelection())
      if($ranges.Count -eq 1){
        $range=$tp.DocumentRange.Clone()
        $range.MoveEndpointByRange('End',$ranges[0],'Start'); $selectionStart=$range.GetText(-1).Length
        $range=$tp.DocumentRange.Clone()
        $range.MoveEndpointByRange('End',$ranges[0],'End'); $selectionEnd=$range.GetText(-1).Length
      }
    } catch {}
  }
  $focused=$false; $targetId=$null; $toggle=$null; $selected=$null; $activation=$false
  if($null -ne $request.x -and $null -ne $request.y){
    $target=Resolve-ActionTarget ($A::FromPoint([System.Windows.Point]::new([double]$request.x,[double]$request.y)))
    $targetId=($target.GetRuntimeId() -join ',')
    try { $toggle=[int]$target.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Current.ToggleState; $activation=$true } catch {}
    try { $selected=$target.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Current.IsSelected; $activation=$true } catch {}
    $ip=$null
    if($target.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$ip)){ $activation=$true }
    $node=$e
    for($i=0;$null -ne $node -and $i -lt 32;$i++){
      if([System.Windows.Automation.Automation]::Compare($node,$target)){ $focused=$true; break }
      $node=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($node)
    }
  }
  # Bounded semantic fingerprint: catches Invoke effects without a model call.
  $top=$e
  for($i=0;$i -lt 32;$i++){
    $parent=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($top)
    if($null -eq $parent -or [System.Windows.Automation.Automation]::Compare($parent,$A::RootElement)){break}
    $top=$parent
  }
  $parts=@(); $modal=$false
  foreach($w in $A::RootElement.FindAll('Children',[System.Windows.Automation.Condition]::TrueCondition)){
    try { if($w.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Current.IsModal){$modal=$true} } catch {}
    if(-not [System.Windows.Automation.Automation]::Compare($w,$top)){continue}
    $parts+=($w.GetRuntimeId() -join ','); $parts+=$w.Current.Name
    if($parts.Count -ge 1200){break}
    foreach($node in $w.FindAll('Descendants',[System.Windows.Automation.Condition]::TrueCondition)){
      if(-not (Is-Private $node) -and -not $node.Current.IsOffscreen){
        $parts+=($node.GetRuntimeId() -join ','); $parts+=$node.Current.Name
        try { $parts+=$node.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch {}
      }
      if($parts.Count -ge 1200){break}
    }
  }
  $hash=[System.Security.Cryptography.SHA256]::Create()
  try { $signature=[Convert]::ToBase64String($hash.ComputeHash([System.Text.Encoding]::UTF8.GetBytes(($parts | ConvertTo-Json -Compress)))) }
  finally { $hash.Dispose() }
  @{ok=$true;is_password=$secret;id=$request.id;selection_start=$selectionStart;selection_end=$selectionEnd;toggle=$toggle;selected=$selected;activation=$activation;signature=$signature;modal=$modal;runtime_id=($e.GetRuntimeId() -join ',');value=$value;text=$text;focused=$focused;target_id=$targetId} | ConvertTo-Json -Compress
}
$nextCleanup = [DateTime]::MinValue
while($true){
  $now = [DateTime]::UtcNow
  if($now -ge $nextCleanup){
    $nextCleanup = $now.AddHours(1)
    Get-ChildItem -Path "$d\*" -File -Include 'observe-*.json','screen-*.png' -ErrorAction SilentlyContinue |
      Where-Object { $_.LastWriteTimeUtc -lt $now.AddHours(-24) } |
      Remove-Item -Force -ErrorAction SilentlyContinue
  }
  if(Test-Path "$d\req.txt"){
    Move-Item "$d\req.txt" "$d\req.processing" -Force -ErrorAction SilentlyContinue
    if(-not (Test-Path "$d\req.processing")){continue}
    $responsePath="$d\resp.txt"
    try{
      # An empty request (dump without a title filter) reads as $null with -Raw;
      # [string] keeps it "" instead of failing every untitled dump with ERR.
      $r=([string](Get-Content "$d\req.processing" -Encoding UTF8 -Raw -ErrorAction Stop)).Trim()
      if($r -like "SCREENSHOT:*"){
        $sid=$r.Substring(11)
        if($sid -cnotmatch '^[a-f0-9]{32}$'){throw 'Invalid screenshot ID'}
        $bounds=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        if($bounds.Width -gt 4096 -or $bounds.Height -gt 4096){throw 'Screenshot size limit'}
        $bitmap=[System.Drawing.Bitmap]::new($bounds.Width,$bounds.Height)
        $graphics=[System.Drawing.Graphics]::FromImage($bitmap)
        try {
          $graphics.CopyFromScreen($bounds.Left,$bounds.Top,0,0,$bounds.Size)
          $bitmap.Save("$d\screen-$sid.tmp",[System.Drawing.Imaging.ImageFormat]::Png)
          Move-Item "$d\screen-$sid.tmp" "$d\screen-$sid.png" -Force -ErrorAction Stop
        } finally { $graphics.Dispose(); $bitmap.Dispose() }
        $res='SCREENSHOT'
      } elseif($r -like "OBSERVE:*"){
        $request=$r.Substring(8) | ConvertFrom-Json -ErrorAction Stop
        if($request.id -cnotmatch '^[a-zA-Z0-9-]{1,80}$'){ throw 'Invalid observation ID' }
        $responsePath="$d\observe-$($request.id).json"
        $res=Observe $request
      } elseif($r -like "RESTORE:*"){
        $t=$r.Substring(8).Trim(); $res=@()
        foreach($w in $A::RootElement.FindAll("Children",[System.Windows.Automation.Condition]::TrueCondition)){
          if($w.Current.Name -like "*$t*"){
            $p=$w.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern)
            $p.SetWindowVisualState([System.Windows.Automation.WindowVisualState]::Normal); try{$w.SetFocus()}catch{}; $res+="RESTORED|$($w.Current.Name)"
          }
        }
        if(-not $res){$res="NONE"}
      } elseif($r -like "FIT:*"){
        $res=@()
        $sw=[int]$r.Substring(4).Trim()
        foreach($w in $A::RootElement.FindAll("Children",[System.Windows.Automation.Condition]::TrueCondition)){
          $n=$w.Current.Name; $b=$w.Current.BoundingRectangle
          if(-not $n -or $n -eq "Program Manager" -or $b.IsEmpty){continue}
          if($b.Right -gt $sw -or $b.Left -lt 0){
            try{
              $p=$w.GetCurrentPattern([System.Windows.Automation.TransformPattern]::Pattern)
              $nx=[Math]::Max(0,[Math]::Min($b.Left,$sw-$b.Width)); $p.Move($nx,[Math]::Max(0,$b.Top)); $res+="MOVED|$n|$nx"
            }catch{}
          }
        }
        if(-not $res){$res="NONE"}
      } else { $res=Dump $r 400 }
    }catch{ $res="ERR $_" }
    finally { Remove-Item "$d\req.processing" -Force -ErrorAction SilentlyContinue }
    try {
      $res | Out-File -Encoding utf8 "$responsePath.tmp" -ErrorAction Stop
      Move-Item "$responsePath.tmp" $responsePath -Force -ErrorAction SilentlyContinue
    } finally { Remove-Item "$responsePath.tmp" -Force -ErrorAction SilentlyContinue }
  }
  Start-Sleep -Milliseconds 80
}
} finally {
  if($locked){ $mutex.ReleaseMutex() }
  $mutex.Dispose()
}
