<p align="center">
  <img src="assets/icon.png" width="96" alt="TuneKeeper 아이콘">
</p>

<h1 align="center">TuneKeeper</h1>

<p align="center">아이폰에 직접 넣은 음악을 PC로 백업하고, 곡 정보·앨범 아트·가사를 채워 주는 Windows용 도구</p>

---

아이튠즈 [동기화]는 PC 보관함에 없는 곡을 아이폰에서 지워 버립니다. 아이폰에만 남아 있는 음악을 안전하게 꺼내 두려고 만들었습니다.
제3자 관리 프로그램에 기기 권한을 맡기지 않도록, 아이폰과의 통신(usbmux · lockdown · AFC)을 Python 표준 라이브러리로 직접 구현했습니다.

## 주요 기능

### 백업
- USB로 연결한 아이폰의 음악을 **읽기만** 해서 PC 폴더로 복사합니다. 아이폰의 파일이나 DB는 바꾸지 않습니다.
- **증분 백업**: 이미 받은 곡은 건너뛰고, 곡 정보만 바뀐 곡은 다시 받지 않고 태그만 고칩니다.
- 아이폰에서 지웠다가 다시 넣어 내부 번호가 바뀐 곡도 곡명·아티스트·재생 시간으로 알아보고 기존 백업과 연결합니다 (중복 방지).
- 아이폰 음악 DB의 정보로 태그를 통일하고 `앨범아티스트/앨범/아티스트 - 곡명.mp3` 구조로 정리합니다.
- 재생 횟수·별점 등은 백업 폴더의 기록(`.tunekeeper`)에 CSV로 남깁니다.
- Apple Music 구독 곡(DRM)은 감지해서 건너뜁니다.

### 정보 채우기
- 유튜브 등에서 받은 MP3나 백업 파일의 빈 정보를 **iTunes Search API**로 찾아 채웁니다.
  곡명·아티스트·앨범·연도·트랙 번호·장르와 600×600 앨범 아트를 넣을 수 있습니다.
- 가사는 **LRCLIB**(공개 가사 DB)에서 가져옵니다. 기존 가사와 가져온 가사를 나란히 미리 보고 고를 수 있습니다.
- 판단이 애매한 곡은 팝업에서 후보를 고르거나 직접 검색·수정합니다. 클립보드의 이미지를 **Ctrl+V**로 붙여넣어 앨범 아트로 쓸 수도 있습니다.
- 백업 폴더에서는 빈 칸만 채우고 파일 이름을 바꾸지 않습니다 (직접 고친 칸은 예외).
- 저장할 때마다 원래 태그를 보관해 두어 **곡 단위로 되돌릴 수 있습니다** (3일 보관).
- 한 번 저장한 곡은 기억해 두었다가 다음에 폴더를 열 때 다시 찾지 않습니다.

### 아이튠즈에 넣기
- 폴더의 곡을 PC 아이튠즈 보관함에 넣고 가사를 읽게 합니다. 이렇게 넣은 곡을 아이폰으로 **끌어다 넣으면** 가사와 앨범 아트가 아이폰에서도 보입니다.
- 파일은 바꾸지 않고, 아이폰은 건드리지 않습니다.

> ⚠️ 아이폰으로 옮길 때는 아이튠즈에서 곡을 **끌어다 넣기만** 하세요. [동기화]를 누르면 PC 보관함에 없는 곡이 아이폰에서 지워질 수 있습니다.

## 필요한 것

- Windows 10/11
- **iTunes** (또는 Apple Devices 앱) — 아이폰 연결에 필요한 Apple Mobile Device Service가 함께 설치됩니다
- 아이폰을 PC에 한 번 연결해 "이 컴퓨터를 신뢰" 해 둔 상태
- 소스로 실행하거나 빌드하려면 Python 3.12

## 실행

### 소스에서 실행

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\python main.py
```

### 실행 파일 만들기

```powershell
.\build.ps1        # 테스트를 모두 통과하면 dist\TuneKeeper.exe 를 만듭니다
```

### 테스트

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -t .
```

## 사용 순서

1. 아이폰을 USB로 연결하고 TuneKeeper를 켭니다.
2. **백업** 화면에서 백업 폴더를 고르고 [백업]을 누릅니다.
3. **정보 채우기** 화면에서 폴더를 고르고 [정보 찾기] → 확인이 필요한 곡 검토 → [저장]을 누릅니다.
4. [아이튠즈에 넣기]를 누른 뒤, 아이튠즈에서 곡을 아이폰으로 끌어다 넣습니다.

## 데이터와 개인정보

| 무엇 | 어디에 |
|---|---|
| 설정·로그 | `%APPDATA%\TuneKeeper` |
| 되돌리기 기록 (3일 보관) | `%APPDATA%\TuneKeeper\undo` |
| 정보 채우기로 저장한 곡 목록 | `%APPDATA%\TuneKeeper\filled.json` |
| 백업 기록·리포트 | 백업 폴더의 `.tunekeeper` |

- 인터넷으로는 [정보 찾기]·직접 검색을 할 때 **곡명과 아티스트 검색어만** 보냅니다 (iTunes Search API, LRCLIB). 그 밖의 정보는 밖으로 나가지 않습니다.
- 아이폰 데이터는 읽기만 합니다.

## 구조

계층 간 참조 방향을 테스트(`tests/test_layers.py`)로 검사합니다.

```
ui ──▶ app ──▶ device   (usbmux · lockdown · TLS · AFC)
         ├──▶ library  (아이폰 음악 DB 읽기)
         ├──▶ storage  (태그 · 백업 기록 · 되돌리기 기록)
         ├──▶ online   (iTunes Search API · LRCLIB)
         └──▶ desktop  (PC 아이튠즈 조종 · 클립보드 이미지)
              모든 계층 ──▶ domain (모델 · 규칙)
```

| 폴더 | 내용 |
|---|---|
| `src/tunekeeper` | 프로그램 본체 |
| `tests` | 단위·화면 테스트 |
| `assets` | 아이콘 |
| `tools` | 아이콘 생성 도구 (개발용) |

## 의존성

- [mutagen](https://github.com/quodlibet/mutagen) — 음원 태그 읽기/쓰기
- [Pillow](https://python-pillow.org/) — 붙여넣은 이미지를 앨범 아트로 변환
- [PyInstaller](https://pyinstaller.org/) — 실행 파일 빌드 (개발용)

아이폰 통신 구현은 [pymobiledevice3](https://github.com/doronz88/pymobiledevice3)를 참고했고, 코드를 가져오지는 않았습니다.

## 라이선스

[MIT License](LICENSE)

이 프로젝트는 Apple과 관계가 없습니다. iPhone, iTunes, Apple Music은 Apple Inc.의 상표입니다.
개인이 소유한 음원을 백업하는 용도로 만들었으며, 저작권이 있는 음원의 배포에 쓰지 마세요.
