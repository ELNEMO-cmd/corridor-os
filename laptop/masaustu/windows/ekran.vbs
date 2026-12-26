' Picks the Windows resolution by the graphics card: with the RTX the full panel, without it a lighter mode.
' Acts only when the card's presence changed since last time, so a resolution chosen by hand stays.
' Installed as C:\Corridor\ekran.vbs, task CorridorEkran (at logon). Log: C:\Corridor\ekran.log
Option Explicit
Dim sh, fso, wmi, ev, stateFile, i, e
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
Set wmi = GetObject("winmgmts:\\.\root\cimv2")
stateFile = "C:\Corridor\ekran.durum"

Sub Log(text)
  Dim f
  On Error Resume Next
  If fso.FileExists("C:\Corridor\ekran.log") Then If fso.GetFile("C:\Corridor\ekran.log").Size > 100000 Then fso.DeleteFile "C:\Corridor\ekran.log"
  Set f = fso.OpenTextFile("C:\Corridor\ekran.log", 8, True)
  f.WriteLine Now & " " & text
  f.Close
End Sub

Function ReadFirst(path)
  Dim f
  ReadFirst = ""
  If fso.FileExists(path) Then
    Set f = fso.OpenTextFile(path, 1)
    If Not f.AtEndOfStream Then ReadFirst = Trim(f.ReadLine)
    f.Close
  End If
End Function

Function Card()
  Dim q
  Set q = wmi.ExecQuery("SELECT Name FROM Win32_VideoController WHERE Name LIKE '%NVIDIA%' AND ConfigManagerErrorCode = 0")
  If q.Count > 0 Then Card = "kartli" Else Card = "kartsiz"
End Function

Function Current()
  ' disp.ps1 without arguments only reports; the first line is "current WxH@R modes: ..."
  Dim f, text, m, re
  sh.Run "powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\Corridor\disp.ps1", 0, True
  Set f = fso.OpenTextFile("C:\Corridor\disp.log", 1)
  text = f.ReadAll
  f.Close
  Set re = New RegExp
  re.Pattern = "current (\d+x\d+@\d+)"
  Set m = re.Execute(text)
  Current = ""
  If m.Count > 0 Then Current = m(0).SubMatches(0)
End Function

Sub Apply()
  Dim state, want, args, f, got
  state = Card()
  If state = ReadFirst(stateFile) Then Exit Sub
  If state = "kartli" Then
    want = "2880x1800@120"
    args = "-W 2880 -H 1800 -R 120"
  Else
    want = "1920x1200@60"
    args = "-W 1920 -H 1200 -R 60"
  End If
  sh.Run "powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\Corridor\disp.ps1 " & args, 0, True
  got = Current()
  Log state & ": istenen " & want & ", olan " & got
  If got = want Then              ' remember only what really happened; otherwise the next check tries again
    Set f = fso.CreateTextFile(stateFile, True)
    f.WriteLine state
    f.Close
  End If
End Sub

On Error Resume Next
' The graphics driver can finish loading long after the logon: look several times during the first minutes.
For i = 1 To 8
  WScript.Sleep 8000 + i * 2000
  Apply
Next
Set ev = wmi.ExecNotificationQuery("SELECT * FROM __InstanceOperationEvent WITHIN 10 WHERE TargetInstance ISA 'Win32_VideoController'")
Do
  Err.Clear
  Set e = ev.NextEvent(60000)     ' also look once a minute, in case an event was missed
  If Err.Number = 0 Then WScript.Sleep 4000
  Err.Clear
  Apply
Loop
