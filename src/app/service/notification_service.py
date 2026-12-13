import asyncio
import logging
from datetime import datetime, timedelta
import httpx
from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from app.repository.notification_repository import NotificationRepository, get_notification_repository
from app.models.notification_model import Notification
from app.schema.notification_schema import (
    NotificationScheduleDTO,
    NotificationResponseDTO,
    NotificationPageResponseDTO,
    NotificationReadAllResponseDTO,
    PushTokenDTO,
)
from app.infrastructure.expo_push import create_expo_push_client, send_expo_push
from app.util.date_util import now_kst

logger = logging.getLogger(__name__)

# 푸시 대상: 만든 지 5분 안 된 알림만 (서버가 멈췄다 켜지거나 처음 배포할 때 지난 알림을 한꺼번에 보내지 않게)
PUSH_WINDOW_MINUTES = 5
# 한 번에 처리할 알림 수
PUSH_BATCH_SIZE = 500


# 환자 알림 목록·읽음 처리 (알림-01)
class NotificationService:

    def __init__(self, repo: NotificationRepository):
        self.repo = repo


    # ORM -> DTO (일정이 지워져 schedule_id가 NULL이면 schedule은 null)
    @staticmethod
    def _to_response(notification: Notification) -> NotificationResponseDTO:
        schedule = notification.schedule
        return NotificationResponseDTO(
            notification_id=notification.notification_id,
            notification_type=notification.notification_type,
            title=notification.title,
            content=notification.content,
            created_at=notification.created_at,
            read_at=notification.read_at,
            request_id=notification.request_id,
            appointment_id=notification.appointment_id,
            schedule=NotificationScheduleDTO(
                schedule_id=schedule.schedule_id,
                title=schedule.title,
                start_at=schedule.start_at
            ) if schedule else None
        )


    # 1. 알림 목록 (최신순, 위기 알림 제외)
    async def get_notifications(self, user_id: int, offset: int, limit: int) -> NotificationPageResponseDTO:
        notifications = await self.repo.find_notifications(user_id, offset, limit)
        total_count = await self.repo.count_notifications(user_id)
        unread_count = await self.repo.count_notifications(user_id, unread_only=True)

        return NotificationPageResponseDTO(
            total_count=total_count,
            total_pages=(total_count + limit - 1) // limit,
            offset=offset,
            limit=limit,
            items=[self._to_response(n) for n in notifications],
            unread_count=unread_count
        )


    # 2. 읽음 처리 - 없거나, 남의 알림이거나, 위기 알림이면 404 (존재 여부를 숨긴다)
    async def read_notification(self, user_id: int, notification_id: int) -> NotificationResponseDTO:
        if not await self.repo.find_notification(user_id, notification_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="알림이 존재하지 않습니다."
            )

        await self.repo.mark_read(user_id, notification_id)
        return self._to_response(await self.repo.find_notification(user_id, notification_id))

    # 3. 모두 읽음 (위기 알림은 목록과 같이 대상에서 뺀다)
    async def read_all(self, user_id: int) -> NotificationReadAllResponseDTO:
        updated_count = await self.repo.mark_all_read(user_id)
        unread_count = await self.repo.count_notifications(user_id, unread_only=True)
        return NotificationReadAllResponseDTO(updated_count=updated_count, unread_count=unread_count)

    # 4. 앱 푸시 토큰 등록 (앱이 로그인·실행할 때)
    async def register_push_token(self, user_id: int, dto: PushTokenDTO) -> None:
        await self.repo.upsert_push_token(user_id, dto.token)

    # 5. 앱 푸시 토큰 삭제 (로그아웃할 때)
    async def delete_push_token(self, user_id: int, dto: PushTokenDTO) -> None:
        await self.repo.delete_push_token(user_id, dto.token)


# ============================================================
# 앱 푸시 발송 스케줄러
# - 알림을 만드는 곳(일정 알림·진료 요청·채팅 등)은 notifications에 행만 넣는다.
#   이 스케줄러가 sent_at이 없는 알림을 Expo 푸시로 보내고 sent_at을 채운다.
# - 토큰이 없는 회원(의사 웹 등)의 알림도 처리한 것으로 sent_at을 채운다.
# - 보내기 전에 sent_at을 commit한다. (발송이 실패해도 같은 알림을 두 번 보내지 않는다. 앱 알림 목록에는 남아 있다)
# ============================================================

class NotificationPushService:

    def __init__(self, repo: NotificationRepository, client: httpx.AsyncClient):
        self.repo = repo
        self.client = client

    @staticmethod
    def _to_message(token: str, notification: Notification) -> dict:
        # content는 비어 있을 수 있다 (Expo는 body가 null이면 거절하므로 빼고 보낸다)
        body = {"body": notification.content} if notification.content else {}
        return {
            "to": token,
            "title": notification.title,
            **body,
            "sound": "default",
            # 앱이 누른 알림의 화면으로 이동할 때 쓴다 (알림 목록 응답과 같은 이름)
            "data": {
                "notificationId": notification.notification_id,
                "notificationType": notification.notification_type.value,
                "requestId": notification.request_id,
                "appointmentId": notification.appointment_id,
            },
        }

    # 1회 실행 -> 보낸 푸시 메시지 수 (lock을 못 잡으면 0)
    async def run_once(self, now: datetime | None = None) -> int:
        now = now or now_kst()

        if not await self.repo.try_acquire_push_lock():
            return 0

        notifications = await self.repo.find_unsent(now - timedelta(minutes=PUSH_WINDOW_MINUTES), PUSH_BATCH_SIZE)
        if not notifications:
            return 0

        tokens = await self.repo.find_push_tokens(list({n.user_id for n in notifications}))
        await self.repo.mark_sent([n.notification_id for n in notifications], now)

        messages = [
            self._to_message(push_token.token, notification)
            for notification in notifications
            for push_token in tokens
            if push_token.user_id == notification.user_id
        ]
        if not messages:
            return 0

        dead_tokens = await send_expo_push(self.client, messages)
        if dead_tokens:
            await self.repo.delete_push_tokens(dead_tokens)
        return len(messages)


async def run_notification_push_loop(
    session_factory: async_sessionmaker[AsyncSession],
    interval_seconds: int = 3
) -> None:
    async with create_expo_push_client() as client:
        while True:
            try:
                async with session_factory() as db:
                    sent_count = await NotificationPushService(NotificationRepository(db), client).run_once()

                if sent_count > 0:
                    logger.info("앱 푸시 %s건 발송", sent_count)

            except Exception:
                logger.exception("앱 푸시 스케줄러 실행 중 오류")

            await asyncio.sleep(interval_seconds)


# 레포지토리 주입 팩토리 함수
def get_notification_service(repo: NotificationRepository = Depends(get_notification_repository)):
    return NotificationService(repo)
