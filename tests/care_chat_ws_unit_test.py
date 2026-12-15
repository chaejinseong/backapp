"""
예약 채팅 실시간 이벤트 단위 테스트 (DB·Redis 없이 실행)

실행 (backapp 에서):
    python tests/care_chat_ws_unit_test.py

1. CareRequestService: 메시지를 보내면 message 이벤트, 상대 메시지를 읽으면 read 이벤트를 Redis로 보낸다.
2. WebSocket /care-requests/{id}/ws: 참여자면 이벤트를 그대로 내려주고, 참여자가 아니면 연결을 거절한다.
실패한 케이스가 있으면 종료 코드 1.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from jose import jwt  # noqa: E402

from main import app  # noqa: E402
from app.util import jwt_token_util  # noqa: E402
from app.service.auth_service import get_auth_service  # noqa: E402
from app.dependencie.auth_dependency import get_current_user  # noqa: E402
from app.dependencie.consent_dependency import require_signup_consents  # noqa: E402
from app.enums.care_request_enum import CareRequestStatus  # noqa: E402
from app.enums.user_enum import UserRole  # noqa: E402
from app.schema.care_request_schema import RequestMessageCreateDTO  # noqa: E402
from app.schema.user_schema import UserClaimDTO  # noqa: E402
from app.service.care_request_service import (  # noqa: E402
    CareRequestService,
    CHAT_EVENT_MESSAGE,
    CHAT_EVENT_READ,
    get_care_request_service,
)

PATIENT = UserClaimDTO(id=1, email="patient@test.com", role=UserRole.PATIENT, social_provider="kakao")

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail="") -> None:
    results.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  -> {detail}"))


# ------------------------------------------------------------
# 1. 서비스: Redis 이벤트 발행
# ------------------------------------------------------------

class FakeRedisRepo:
    def __init__(self):
        self.published: list[tuple[str, str]] = []

    async def publish(self, channel: str, message: str) -> None:
        self.published.append((channel, message))


class FakeCareRepo:
    def __init__(self, read_count: int):
        self.read_count = read_count
        self.request = SimpleNamespace(
            request_id=7, patient_id=PATIENT.id, status=CareRequestStatus.CONNECTED,
            matched_hospital_id=3, matched_hospital=SimpleNamespace(name="테스트병원"),
        )

    async def find_request(self, request_id: int):
        return self.request

    async def mark_messages_read(self, request_id, patient_id, from_patient, now) -> int:
        return self.read_count

    async def find_messages(self, request_id, after_id):
        return []

    async def find_accepted_doctor_id(self, request_id, hospital_id):
        return 2

    async def create_message(self, values: dict, notification_rows: list[dict]):
        return SimpleNamespace(message_id=11, sender=None, read_at=None, **values)


def service_with(read_count: int) -> tuple[CareRequestService, FakeRedisRepo]:
    redis_repo = FakeRedisRepo()
    return CareRequestService(FakeCareRepo(read_count), None, None, redis_repo), redis_repo


async def service_cases() -> None:
    service, redis_repo = service_with(read_count=0)
    await service.send_message(PATIENT, 7, RequestMessageCreateDTO(content="안녕하세요"))
    check("메시지 보내기 -> message 이벤트", redis_repo.published == [("care-chat:7", CHAT_EVENT_MESSAGE)], redis_repo.published)

    service, redis_repo = service_with(read_count=2)
    await service.get_messages(PATIENT, 7, None)
    check("상대 메시지 읽음 -> read 이벤트", redis_repo.published == [("care-chat:7", CHAT_EVENT_READ)], redis_repo.published)

    service, redis_repo = service_with(read_count=0)
    await service.get_messages(PATIENT, 7, None)
    check("읽을 메시지 없음 -> 이벤트 없음", redis_repo.published == [], redis_repo.published)


# ------------------------------------------------------------
# 2. WebSocket 엔드포인트
# ------------------------------------------------------------

EVENTS = [CHAT_EVENT_MESSAGE, CHAT_EVENT_READ]


class FakeSocketService:
    async def check_chat_member(self, current_user: UserClaimDTO, request_id: int) -> None:
        if request_id != 7:
            raise HTTPException(status_code=403, detail="채팅 참여자가 아닙니다.")

    async def listen_chat_events(self, request_id: int):
        for event in EVENTS:
            yield event
        await asyncio.Event().wait()  # 연결이 끊길 때까지 기다린다


class FakeAuthService:
    async def is_blacklisted_token(self, token: str) -> bool:
        return False


def token_for(user: UserClaimDTO) -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=5)
    claims = {**user.model_dump(mode="json"), "typ": jwt_token_util.TOKEN_TYPE_ACCESS, "exp": exp}
    return jwt.encode(claims, jwt_token_util.SECRET_KEY, algorithm=jwt_token_util.ALGORITHM)


def socket_cases() -> None:
    client = TestClient(app)  # with 없이 만들어 lifespan(DB·Redis 연결)을 실행하지 않는다
    app.dependency_overrides[require_signup_consents] = lambda: PATIENT
    app.dependency_overrides[get_care_request_service] = FakeSocketService

    # 실제 get_current_user: 앱은 Bearer 헤더, 웹은 access_token 쿠키
    app.dependency_overrides[get_auth_service] = FakeAuthService
    token = token_for(PATIENT)
    with client.websocket_connect("/care-requests/7/ws", headers={"Authorization": f"Bearer {token}"}) as websocket:
        check("Bearer 헤더로 연결", websocket.receive_text() == EVENTS[0])
    client.cookies.set("access_token", token)
    with client.websocket_connect("/care-requests/7/ws") as websocket:
        check("access_token 쿠키로 연결", websocket.receive_text() == EVENTS[0])
    client.cookies.clear()

    app.dependency_overrides[get_current_user] = lambda: PATIENT

    with client.websocket_connect("/care-requests/7/ws") as websocket:
        received = [websocket.receive_text() for _ in EVENTS]
    check("참여자 -> 이벤트를 순서대로 받음", received == EVENTS, received)

    try:
        with client.websocket_connect("/care-requests/8/ws"):
            pass
        check("참여자가 아님 -> 연결 거절", False, "연결됨")
    except WebSocketDisconnect:
        check("참여자가 아님 -> 연결 거절", True)
    except Exception as error:  # 서버가 HTTP 403 응답으로 거절하면 TestClient가 WebSocketDenialResponse를 던진다
        check("참여자가 아님 -> 연결 거절", getattr(error, "status_code", None) == 403, repr(error))

    app.dependency_overrides.clear()


def main() -> int:
    asyncio.run(service_cases())
    socket_cases()
    failed = sum(1 for _, ok, _ in results if not ok)
    print(f"\n결과: {len(results) - failed}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
