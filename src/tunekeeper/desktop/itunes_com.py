"""PC 아이튠즈를 COM(iTunes.Application)으로 조종한다.

추가 라이브러리 없이 윈도우 기본 PowerShell을 띄워 스크립트를 실행하고,
결과는 한 줄에 하나씩 JSON으로 받는다.

하는 일은 두 가지뿐이다.
- 보관함에 없는 파일을 보관함에 추가 (LibraryPlaylist.AddFile)
- 곡의 가사(Lyrics)를 한 번 읽기 → 아이튠즈가 파일 속 가사를 보관함에 올려,
  아이폰으로 끌어다 넣을 때 가사 본문이 함께 간다 (2026-12-06 실기기 확인)
가사를 '대입'하면 아이튠즈가 파일을 다시 써서 날짜가 연도로 줄어드는 등 태그가 바뀌므로 하지 않는다.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Iterator

from tunekeeper.domain.errors import ItunesError

# 경로 목록은 임시 파일(UTF-8)로 넘긴다: 명령줄 길이·따옴표 문제를 피하려고
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
function Out-Event($h) { [Console]::Out.WriteLine((ConvertTo-Json -Compress $h)); [Console]::Out.Flush() }
$paths = [IO.File]::ReadAllLines('__LIST__', [Text.Encoding]::UTF8)
try { $it = New-Object -ComObject iTunes.Application }
catch { Out-Event @{ type = 'fatal'; error = $_.Exception.Message }; exit 2 }
$lib = $it.LibraryPlaylist
$known = @{}
foreach ($t in @($lib.Tracks)) {
  try { if ($t.Kind -eq 1 -and $t.Location) { $known[$t.Location.ToLower()] = $t } } catch {}
}
Out-Event @{ type = 'ready'; library = $known.Count }
foreach ($p in $paths) {
  if (-not $p) { continue }
  try {
    $t = $known[$p.ToLower()]
    $added = $false
    if (-not $t) {
      $op = $lib.AddFile($p)
      while ($op -and $op.InProgress) { Start-Sleep -Milliseconds 50 }
      if ($op -and $op.Tracks -and $op.Tracks.Count -gt 0) { $t = $op.Tracks.Item(1); $added = $true }
    }
    if (-not $t) { Out-Event @{ type = 'item'; path = $p; error = 'add failed' }; continue }
    $lyr = [string]$t.Lyrics
    Out-Event @{ type = 'item'; path = $p; added = $added; lyrics = $lyr.Length }
  } catch {
    Out-Event @{ type = 'item'; path = $p; error = $_.Exception.Message }
  }
}
Out-Event @{ type = 'end' }
"""


def _encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


class PowerShellItunes:
    """실제 아이튠즈. run(paths, cancel)이 이벤트 dict를 차례로 내보낸다."""

    def __init__(self, exe: str = "powershell.exe"):
        self.exe = exe

    def run(self, paths: list[Path], cancel: threading.Event | None = None) -> Iterator[dict]:
        fd, list_file = tempfile.mkstemp(prefix="tunekeeper_", suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(str(p) for p in paths))
            script = SCRIPT.replace("__LIST__", list_file.replace("'", "''"))
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.Popen(
                    [self.exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-EncodedCommand", _encoded(script)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    creationflags=flags)
            except OSError as e:
                raise ItunesError(f"PowerShell을 실행할 수 없습니다: {e}") from e
            try:
                for raw in proc.stdout:
                    if cancel is not None and cancel.is_set():
                        proc.kill()
                        return
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
                proc.wait()
                if proc.returncode not in (0, None):
                    err = proc.stderr.read().decode("utf-8", "replace").strip()
                    if err:
                        raise ItunesError(err.splitlines()[0][:200])
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.stdout.close()
                proc.stderr.close()
        finally:
            try:
                os.remove(list_file)
            except OSError:
                pass
