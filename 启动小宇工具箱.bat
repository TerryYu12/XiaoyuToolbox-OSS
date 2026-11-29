@echo off
REM ============================================================
REM 编码约定：本文件是 GBK（ANSI 936），不要用 UTF-8 保存——
REM 中文批处理由 cmd 按控制台代码页解析，存成 UTF-8 会让行结构错乱，
REM 把注释和横幅拆成命令执行（2026-09-24 实测踩到：连 REM 里的
REM 盘符路径都被当命令跑了）。要改本文件，请用 GBK 另存。
REM ============================================================
cd /d "%~dp0"
title 小宇工具箱 · AI 开发者驾驶舱
echo ======================================================
echo   小宇工具箱 (Xiaoyu Toolbox) v2.0 - 桌面客户端
echo ------------------------------------------------------
echo   Ctrl+Shift+T   选中文本 -^> 翻译为中文
echo   Ctrl+Shift+E   选中文本 -^> 翻译为英文
echo   Ctrl+Alt+S     框选屏幕 -^> OCR识别并翻译
echo ------------------------------------------------------
echo   系统托盘：双击或右键呼出小宇驾驶舱独立桌面窗口
echo ======================================================

REM 优先启动项目根目录的 exe：frozen 数据文件落在 exe 同目录，
REM 若启动 dist\ 下的副本，账号矩阵/缓存会切到 dist\（表现为"账号矩阵消失"）。
if exist "XiaoyuToolbox.exe" (
  start "" "XiaoyuToolbox.exe"
) else if exist "dist\XiaoyuToolbox.exe" (
  start "" "dist\XiaoyuToolbox.exe"
) else if exist ".venv\Scripts\pythonw.exe" (
  REM 必须用项目 venv：uv 建的 venv 是重定向器结构，进程命令行会显示基础解释器路径，
  REM 但只要从 .venv 启动，加载的就是 venv 的 site-packages（含 cryptography/win32crypt）。
  REM 旧兜底指向另一个项目的 venv，该文件早已不存在 → 双击必 [ERROR]（2026-09-24 修）。
  start "" ".venv\Scripts\pythonw.exe" toolbox_main.py
) else (
  echo.
  echo [ERROR] 找不到可用解释器：既没有 XiaoyuToolbox.exe，也没有 .venv\Scripts\pythonw.exe
  echo         项目虚拟环境缺失或损坏，重建 .venv 后再试
  pause
)
