@echo off
rem OCR every image in a folder; text goes to "<folder>_text". Drag a folder onto this file or run: ocr-folder.bat C:\scans\letters
if "%~1"=="" (
    echo usage: ocr-folder.bat ^<image folder^>
    exit /b 1
)
wsl -d Ubuntu --cd "%~dp0wsl" -- bash ocr-folder.sh "%~f1"
