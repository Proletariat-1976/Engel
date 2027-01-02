Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = ""
envVenv = sh.ExpandEnvironmentStrings("%ENGEL_VENV%")
If Len(envVenv) > 0 And envVenv <> "%ENGEL_VENV%" Then
  cand = fso.BuildPath(envVenv, "Scripts\pythonw.exe")
  If fso.FileExists(cand) Then pyw = cand
End If
If pyw = "" And LCase(fso.GetFileName(dir)) = "language revolution" Then
  cand = fso.BuildPath(fso.GetParentFolderName(dir), "Language Revolution Sandbox-Free\.venv\Scripts\pythonw.exe")
  If fso.FileExists(cand) Then pyw = cand
End If
If pyw = "" Then pyw = fso.BuildPath(dir, ".venv\Scripts\pythonw.exe")
If Not fso.FileExists(pyw) Then
  MsgBox "Missing Python virtual environment. Run uv sync or see RUNTIME.md for setup instructions.", 16, "Engel"
  WScript.Quit 1
End If
sh.CurrentDirectory = dir
extraArgs = ""
For i = 0 To WScript.Arguments.Count - 1
  extraArgs = extraArgs & " """ & WScript.Arguments(i) & """"
Next
sh.Run """" & pyw & """ -E -s -B -X utf8 -m app.main" & extraArgs, 1, False
