Option Explicit
Dim shell, fso, here, root, node, serverPath, pageUrl, healthUrl, attempt, ready, isReady, ps
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
root = fso.GetParentFolderName(fso.GetParentFolderName(here))
node = "C:\Program Files\WindowsApps\OpenAI.CodexPrimaryRuntime.v26-1119-907-0_26.1119.907.0_x64__3k8sg7r9htsxt\dependencies\node\bin\node.exe"
serverPath = fso.BuildPath(root, "office_server.mjs")
pageUrl = "http://127.0.0.1:8776/?build=office-owner-reply-stable-v12#office"
healthUrl = "http://127.0.0.1:8776/api/health"
If Not fso.FileExists(node) Then
  MsgBox "The bundled Codex runtime could not be found on this computer.", vbExclamation, "Brokerage Office"
  WScript.Quit 1
End If
If Not fso.FileExists(serverPath) Then
  MsgBox "The office server file is missing: " & serverPath, vbCritical, "Brokerage Office"
  WScript.Quit 1
End If
Set ready = CreateObject("MSXML2.XMLHTTP")
isReady = False
For attempt = 1 To 3
  On Error Resume Next
  ready.Open "GET", healthUrl, False
  ready.Send
  If Err.Number = 0 And ready.Status = 200 Then
    If InStr(1, ready.responseText, "office-owner-reply-stable-v12", vbTextCompare) > 0 Then isReady = True
  End If
  Err.Clear
  On Error GoTo 0
  If isReady Then Exit For
Next
If Not isReady Then
  shell.Environment("PROCESS")("WASITX_OFFICE_ROOT") = root
  ps = "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'node.exe' -and $_.CommandLine -match 'office_server[.]mjs' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
  shell.Run "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command " & Chr(34) & ps & Chr(34), 0, True
  WScript.Sleep 500
  shell.Run Chr(34) & node & Chr(34) & " " & Chr(34) & serverPath & Chr(34), 0, False
  For attempt = 1 To 30
    WScript.Sleep 500
    On Error Resume Next
    ready.Open "GET", healthUrl, False
    ready.Send
    If Err.Number = 0 And ready.Status = 200 Then
      If InStr(1, ready.responseText, "office-owner-reply-stable-v12", vbTextCompare) > 0 Then isReady = True
    End If
    Err.Clear
    On Error GoTo 0
    If isReady Then Exit For
  Next
End If
If Not isReady Then
  MsgBox "The office could not start. Try again or show this message to the executive manager.", vbExclamation, "Brokerage Office"
  WScript.Quit 1
End If
shell.Run pageUrl, 1, False

