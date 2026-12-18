' 后台启动：网页 + 录制端，全都没有窗口；关掉任何窗口都不影响
' 双击运行即可；停止请用「停止后台.bat」
'
' 这里只负责叫 Python 去启动、按结果弹提示；逻辑在 start_backend.py 里。
' 原因：.vbs 对编码敏感（UTF-8 会被按 ANSI 读，中文会吞掉引号），越简单越不容易坏。
Option Explicit

Dim sh, fso, here, rc

Set sh  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

here = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = here

rc = sh.Run("cmd /c python start_backend.py", 0, True)

If rc = 0 Then
    sh.Popup "已在后台启动：" & vbCrLf & _
             "  网页 http://127.0.0.1:8787" & vbCrLf & _
             "  录制端（无窗口，跟随网页自动启动）" & vbCrLf & vbCrLf & _
             "现在关掉任何窗口都不会停录制。", 5, "BiliLiveDanmakuRec · 已启动", 64
ElseIf rc = 2 Then
    sh.Popup "站点已经在 8787 上跑着了，不用重复启动。" & vbCrLf & vbCrLf & _
             "要停就用「停止后台.bat」。", 5, "BiliLiveDanmakuRec · 已在运行", 64
Else
    sh.Popup "启动失败（返回码 " & rc & "）。" & vbCrLf & vbCrLf & _
             "详情看 data\_logs\webapp.out.log", 0, "BiliLiveDanmakuRec · 启动失败", 16
End If
