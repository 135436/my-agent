' 由 Windows 计划任务调用：静默执行 keepalive.sh（不弹出黑窗口）
' 如 Git 安装路径不同，请修改下面的 bash.exe 路径
Set sh = CreateObject("WScript.Shell")
sh.Run """D:\Downloads\Git\usr\bin\bash.exe"" -lc ""cd /d/2026-10-24-15-31-31/llm-agent-platform && bash keepalive.sh""", 0, False
