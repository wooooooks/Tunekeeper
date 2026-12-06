# dist\TuneKeeper.exe 빌드 (창 모드, 단일 파일)
# PowerShell 5.1은 네이티브 프로그램의 stderr 출력을 오류로 취급하므로 종료 코드로만 판단한다.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

& .\.venv\Scripts\python.exe -m unittest discover -s tests -t . 2>&1 | ForEach-Object { "$_" }
if ($LASTEXITCODE -ne 0) { Write-Host "테스트 실패로 빌드를 중단합니다."; exit 1 }

& .\.venv\Scripts\pyinstaller.exe --noconfirm --clean --onefile --windowed --name TuneKeeper --icon assets\icon.ico --add-data "assets\icon.ico;assets" --add-data "assets\icon.png;assets" --add-data "assets\icon_small.png;assets" --paths src main.py 2>&1 | ForEach-Object { "$_" }
if ($LASTEXITCODE -ne 0) { Write-Host "빌드 실패"; exit 1 }

Write-Host "완료: dist\TuneKeeper.exe"
