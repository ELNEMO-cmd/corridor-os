$ErrorActionPreference = 'Stop'
Get-Service -Name 'Looking Glass (host)' | Out-Null

# B7 reports a clean stop after it exhausts capture retries. Check the service
# directly so a clean stop and a crash both get a later restart.
$watchdog = {
    $ErrorActionPreference = 'Stop'
    $service = Get-Service -Name 'Looking Glass (host)'
    if ($service.Status -eq 'Stopped' -and $service.StartType -eq 'Automatic') {
        Start-Service -InputObject $service
    }
}

$command = [System.Security.SecurityElement]::Escape("$PSHOME\powershell.exe")
$arguments = [System.Security.SecurityElement]::Escape(
    '-NoProfile -NonInteractive -Command "& {' + $watchdog.ToString() + '}"')
$start = (Get-Date).AddMinutes(1).ToString('s')
# Task Scheduler repeats a trigger indefinitely when it has no Duration.
$definition = @"
<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <TimeTrigger>
      <Repetition><Interval>PT1M</Interval></Repetition>
      <StartBoundary>$start</StartBoundary>
    </TimeTrigger>
  </Triggers>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT1M</ExecutionTimeLimit>
  </Settings>
  <Actions>
    <Exec>
      <Command>$command</Command>
      <Arguments>$arguments</Arguments>
    </Exec>
  </Actions>
</Task>
"@
Register-ScheduledTask -TaskName 'Corridor Looking Glass Recovery' -Xml $definition -User 'SYSTEM' -Force | Out-Null
