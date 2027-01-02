Option Explicit

Dim fso, sh, dir, icon, hereOnly, addDesktop, i, arg
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

dir = fso.GetParentFolderName(WScript.ScriptFullName)
icon = fso.BuildPath(dir, "frontend\favicon.ico")

hereOnly = False
addDesktop = False
For i = 0 To WScript.Arguments.Count - 1
  arg = LCase(Trim(WScript.Arguments(i)))
  If arg = "--here-only" Then
    hereOnly = True
  ElseIf arg = "--desktop" Then
    addDesktop = True
  End If
Next

Function ResolveIconPath(srcIcon)
  ResolveIconPath = srcIcon
  If Not fso.FileExists(srcIcon) Then Exit Function
  On Error Resume Next
  Dim localApp, targetDir, targetIcon
  localApp = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%")
  If Len(localApp) > 0 And InStr(localApp, "%") = 0 And fso.FolderExists(localApp) Then
    targetDir = fso.BuildPath(localApp, "Engel")
    If Not fso.FolderExists(targetDir) Then fso.CreateFolder targetDir
    targetIcon = fso.BuildPath(targetDir, "app.ico")
    fso.CopyFile srcIcon, targetIcon, True
    If Err.Number = 0 And fso.FileExists(targetIcon) Then
      ResolveIconPath = targetIcon
    End If
  End If
  Err.Clear
  On Error GoTo 0
End Function

Sub WriteShortcut(lnkPath)
  Dim sc, pyw, launcher, wscriptPath
  Set sc = sh.CreateShortcut(lnkPath)
  pyw = fso.BuildPath(dir, "runtime\pythonw.exe")
  launcher = fso.BuildPath(dir, "launch_engel.vbs")
  If fso.FileExists(pyw) Then
    sc.TargetPath = pyw
    sc.Arguments = "-E -s -B -X utf8 -m app.main"
  ElseIf fso.FileExists(launcher) Then
    wscriptPath = sh.ExpandEnvironmentStrings("%SystemRoot%\System32\wscript.exe")
    sc.TargetPath = wscriptPath
    sc.Arguments = """" & launcher & """"
  Else
    MsgBox "Could not find runtime\pythonw.exe or launch_engel.vbs in:" & vbCrLf & dir, 16, "Engel"
    WScript.Quit 1
  End If
  sc.WorkingDirectory = dir
  sc.Description = "Engel"
  If fso.FileExists(icon) Then
    sc.IconLocation = ResolveIconPath(icon) & ",0"
  End If
  sc.Save
End Sub

Dim localLnk, deskLnk, answer
localLnk = fso.BuildPath(dir, "Engel.lnk")
WriteShortcut localLnk

If addDesktop Then
  deskLnk = fso.BuildPath(sh.SpecialFolders("Desktop"), "Engel.lnk")
  WriteShortcut deskLnk
ElseIf Not hereOnly Then
  answer = MsgBox("Created shortcut:" & vbCrLf & localLnk & vbCrLf & vbCrLf & "Also create an Engel shortcut on your Desktop?", 36, "Engel")
  If answer = 6 Then
    deskLnk = fso.BuildPath(sh.SpecialFolders("Desktop"), "Engel.lnk")
    WriteShortcut deskLnk
  End If
End If
