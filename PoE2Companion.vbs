' Silent launcher for PoE2 Companion (no console window)
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = root & "\venv\Scripts\pythonw.exe"
If Not fso.FileExists(pyw) Then
  MsgBox "Khong tim thay " & pyw & vbCrLf & "Chay Setup.bat truoc.", 16, "PoE2 Companion"
  WScript.Quit 1
End If
sh.CurrentDirectory = root
sh.Run """" & pyw & """ """ & root & "\app\main.py""", 0, False
