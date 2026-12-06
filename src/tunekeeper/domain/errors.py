"""사용자에게 보여 줄 수 있는 오류. 메시지는 그대로 화면에 띄울 수 있게 쓴다."""


class MuError(Exception):
    """이 프로그램의 모든 예상된 오류의 부모."""


class DeviceServiceUnavailableError(MuError):
    def __init__(self, detail: str = ""):
        super().__init__("Apple Mobile Device Service에 연결할 수 없습니다. "
                         "iTunes가 설치되어 있는지 확인해 주세요." + (f" ({detail})" if detail else ""))


class DeviceNotFoundError(MuError):
    def __init__(self):
        super().__init__("USB로 연결된 아이폰이 없습니다. 케이블을 연결하고 잠금을 해제해 주세요.")


class DeviceNotTrustedError(MuError):
    def __init__(self):
        super().__init__("이 PC가 아이폰에서 신뢰되지 않았습니다. "
                         "아이폰 화면의 '이 컴퓨터를 신뢰하겠습니까?'에서 '신뢰'를 눌러 주세요.")


class DeviceLockedError(MuError):
    def __init__(self):
        super().__init__("아이폰이 잠겨 있습니다. 잠금을 해제한 뒤 다시 시도해 주세요.")


class DeviceDisconnectedError(MuError):
    def __init__(self, detail: str = ""):
        super().__init__("아이폰 연결이 끊겼습니다." + (f" ({detail})" if detail else ""))


class DeviceProtocolError(MuError):
    """기기가 예상하지 못한 응답을 보냈을 때."""


class LibraryReadError(MuError):
    """음악 DB를 읽을 수 없을 때."""


class InsufficientSpaceError(MuError):
    def __init__(self, needed: int, free: int):
        self.needed, self.free = needed, free
        super().__init__(f"백업 폴더의 디스크 공간이 부족합니다. "
                         f"필요 {needed / 1024**2:,.0f} MB / 여유 {free / 1024**2:,.0f} MB")


class BackupCancelled(MuError):
    def __init__(self):
        super().__init__("사용자가 백업을 취소했습니다.")


class UnsupportedTagFormatError(MuError):
    def __init__(self, suffix: str):
        super().__init__(f"태그 기록을 지원하지 않는 형식입니다: {suffix}")


class OnlineError(MuError):
    def __init__(self, detail: str = ""):
        super().__init__("인터넷 검색에 실패했습니다." + (f" ({detail})" if detail else ""))


class ItunesError(MuError):
    def __init__(self, detail: str = ""):
        super().__init__("아이튠즈를 조종하지 못했습니다." + (f" ({detail})" if detail else ""))


class ArtImageError(MuError):
    """붙여넣은 이미지를 앨범 아트로 쓸 수 없을 때."""


class RateLimitedError(OnlineError):
    """검색 서버가 요청이 너무 많다고 거부했을 때 (잠시 쉬었다 다시 시도)."""
    def __init__(self, detail: str = ""):
        MuError.__init__(self, "검색 요청이 너무 많아 잠시 거부되었습니다." + (f" ({detail})" if detail else ""))
