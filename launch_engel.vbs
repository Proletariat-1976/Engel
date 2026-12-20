Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = fso.BuildPath(dir, ".venv\Scripts\pythonw.exe")
If Not fso.FileExists(pyw) Then
  MsgBox "Run uv sync --frozen --no-install-project in the project root first.", 16, "Engel"
  WScript.Quit 1
End If
sh.CurrentDirectory = dir
extraArgs = ""
For i = 0 To WScript.Arguments.Count - 1
  extraArgs = extraArgs & " """ & WScript.Arguments(i) & """"
Next
sh.Run """" & pyw & """ -E -s -B -X utf8 -m app.main" & extraArgs, 1, False
