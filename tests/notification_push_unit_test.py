"""
앱 푸시 발송 스케줄러 단위 테스트 (DB 없이, Expo 서버 대신 httpx.MockTransport)

실행 (backapp 에서):
    python tests/notification_push_unit_test.py

NotificationPushService.run_once:
- 토큰이 있는 회원의 알림만 Expo로 보내고, 대상 알림은 모두 sent_at을 채운다. (보내기 전에)
- content가 없으면 body를 빼고 보낸다. data에 화면 이동용 값을 넣는다.
- Expo가 DeviceNotRegistered로 답한 토큰은 지운다.
- lock을 못 잡으면 아무것도 하지 않는다.
실패한 케이스가 있으면 종료 코드 1.
"""
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import httpx  # noqa: E402

from app.enums.notification_enum import NotificationType  # noqa: E402
from app.models.notification_model import Notification  # noqa: E402
from app.models.push_token_model import PushToken  # noqa: E402
from app.service.notification_service import NotificationPushService, PUSH_WINDOW_MINUTES  # noqa: E402

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 12, 10, 0, tzinfo=KST)
LIVE_TOKEN = "ExponentPushToken[live]"
DEAD_TOKEN = "ExponentPushToken[dead]"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail="") -> None:
    results.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  -> {detail}"))


class FakeNotificationRepo:
    def __init__(self, lock: bool, notifications: list[Notification], tokens: list[PushToken]):
        self.lock = lock
        self.notifications = notifications
        self.tokens = tokens
        self.calls: list[str] = []
        self.since: datetime | None = None
        self.marked: list[int] = []
        self.deleted: list[str] = []

    async def try_acquire_push_lock(self) -> bool:
        return self.lock

    async def find_unsent(self, since: datetime, limit: int) -> list[Notification]:
        self.since = since
        return self.notifications

    async def find_push_tokens(self, user_ids: list[int]) -> list[PushToken]:
        return [t for t in self.tokens if t.user_id in user_ids]

    async def mark_sent(self, notification_ids: list[int], now: datetime) -> None:
        self.calls.append("mark_sent")
        self.marked = notification_ids

    async def delete_push_tokens(self, tokens: list[str]) -> None:
        self.deleted = tokens


def expo_client(sent: list[dict], calls: list[str]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append("send")
        messages = json.loads(request.content)
        sent.extend(messages)
        tickets = [
            {"status": "error", "message": "not registered", "details": {"error": "DeviceNotRegistered"}}
            if m["to"] == DEAD_TOKEN else {"status": "ok", "id": "ticket"}
            for m in messages
        ]
        return httpx.Response(200, json={"data": tickets})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def notification(notification_id: int, user_id: int, content: str | None) -> Notification:
    return Notification(
        notification_id=notification_id, user_id=user_id, notification_type=NotificationType.CHAT,
        title="새 메시지가 도착했어요", content=content, request_id=7, appointment_id=None, created_at=NOW,
    )


async def cases() -> None:
    notifications = [
        notification(1, user_id=10, content="테스트병원에서 메시지를 보냈어요."),
        notification(2, user_id=20, content=None),
        notification(3, user_id=30, content="토큰 없는 회원"),
    ]
    tokens = [PushToken(user_id=10, token=LIVE_TOKEN), PushToken(user_id=20, token=DEAD_TOKEN)]
    repo = FakeNotificationRepo(True, notifications, tokens)
    sent: list[dict] = []
    async with expo_client(sent, repo.calls) as client:
        count = await NotificationPushService(repo, client).run_once(NOW)

    check("토큰 있는 회원 2명에게 발송", count == 2 and [m["to"] for m in sent] == [LIVE_TOKEN, DEAD_TOKEN], sent)
    check("대상 알림 3건 모두 sent_at 기록", repo.marked == [1, 2, 3], repo.marked)
    check("발송 전에 sent_at 기록", repo.calls == ["mark_sent", "send"], repo.calls)
    check("최근 5분 알림만 조회", repo.since == NOW - timedelta(minutes=PUSH_WINDOW_MINUTES), repo.since)
    check(
        "제목·내용·화면 이동 값",
        sent[0]["title"] == "새 메시지가 도착했어요" and sent[0]["body"] == "테스트병원에서 메시지를 보냈어요."
        and sent[0]["data"] == {"notificationId": 1, "notificationType": "chat", "requestId": 7, "appointmentId": None},
        sent[0],
    )
    check("내용이 없으면 body 없이", "body" not in sent[1], sent[1])
    check("DeviceNotRegistered 토큰 삭제", repo.deleted == [DEAD_TOKEN], repo.deleted)

    repo = FakeNotificationRepo(False, notifications, tokens)
    sent = []
    async with expo_client(sent, repo.calls) as client:
        count = await NotificationPushService(repo, client).run_once(NOW)
    check("lock 실패 -> 아무것도 안 함", count == 0 and repo.calls == [] and repo.since is None, repo.calls)

    repo = FakeNotificationRepo(True, [notification(3, user_id=30, content="토큰 없음")], tokens)
    sent = []
    async with expo_client(sent, repo.calls) as client:
        count = await NotificationPushService(repo, client).run_once(NOW)
    check("토큰 없는 회원뿐 -> 기록만 하고 발송 안 함", count == 0 and repo.calls == ["mark_sent"] and repo.marked == [3], repo.calls)


def main() -> int:
    asyncio.run(cases())
    failed = sum(1 for _, ok, _ in results if not ok)
    print(f"\n결과: {len(results) - failed}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
