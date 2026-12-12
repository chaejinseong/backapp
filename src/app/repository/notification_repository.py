from datetime import datetime, timedelta, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.infrastructure.postgresql import get_postgresql_db
from fastapi import Depends

# 모델, ORM
from app.models.notification_model import Notification
from app.models.push_token_model import PushToken
from app.enums.notification_enum import NotificationType
from sqlalchemy import select, update, delete, func
from sqlalchemy.dialects.postgresql import insert

# advisory lock 키 (다른 스케줄러 20261125~20261208과 겹치지 않게)
PUSH_LOCK_KEY = 20261212   # 푸시 발송 스케줄러: 여러 워커 중 1개만 실행

KST = timezone(timedelta(hours=9)) # UTC+9


# 내 알림 중 목록에 보이는 것 (위기 알림 제외, 알림-01 규칙)
def visible(user_id: int):
    return (
        Notification.user_id == user_id,
        Notification.notification_type != NotificationType.CRISIS
    )


class NotificationRepository:

    # 생성자 주입
    def __init__(self, db: AsyncSession):
        self.db = db


    # 1. 알림 목록 (최신순, 같은 시각이면 id 큰 것 먼저, 일정 함께 로드)
    async def find_notifications(self, user_id: int, offset: int, limit: int) -> list[Notification]:
        query = (
            select(Notification)
            .where(*visible(user_id))
            .options(selectinload(Notification.schedule))
            .order_by(Notification.created_at.desc(), Notification.notification_id.desc())
            .offset(offset)
            .limit(limit)
        )

        result = await self.db.execute(query)
        return list(result.scalars().all())


    # 2. 알림 개수 (unread_only면 안 읽은 것만)
    async def count_notifications(self, user_id: int, unread_only: bool = False) -> int:
        query = select(func.count()).select_from(Notification).where(*visible(user_id))
        if unread_only:
            query = query.where(Notification.read_at.is_(None))

        result = await self.db.execute(query)
        return result.scalar_one()


    # 3. 내 알림 1건 (위기 알림 제외, 일정 함께 로드)
    # - populate_existing: 읽음 처리 직후 다시 조회할 때 DB 값으로 덮어쓴다.
    async def find_notification(self, user_id: int, notification_id: int) -> Notification | None:
        query = (
            select(Notification)
            .where(Notification.notification_id == notification_id, *visible(user_id))
            .options(selectinload(Notification.schedule))
            .execution_options(populate_existing=True)
        )

        result = await self.db.execute(query)
        return result.scalar_one_or_none()


    # 4. 읽음 처리 (안 읽은 경우에만 기록 -> 처음 읽은 시각 보존)
    async def mark_read(self, user_id: int, notification_id: int) -> None:
        await self.db.execute(
            update(Notification)
            .where(
                Notification.notification_id == notification_id,
                Notification.read_at.is_(None),
                *visible(user_id)
            )
            .values(read_at=datetime.now(KST))
        )
        await self.db.commit()

    # 5. 모두 읽음 (안 읽은 것만, 위기 알림 제외) -> 바꾼 개수
    async def mark_all_read(self, user_id: int) -> int:
        result = await self.db.execute(
            update(Notification)
            .where(Notification.read_at.is_(None), *visible(user_id))
            .values(read_at=datetime.now(KST))
        )
        await self.db.commit()
        return result.rowcount


    # ------------------------------------------------------------
    # 앱 푸시
    # ------------------------------------------------------------

    # 6. 푸시 토큰 등록: 같은 토큰이 있으면(같은 기기에서 다른 회원 로그인) 이 회원으로 바꾼다.
    async def upsert_push_token(self, user_id: int, token: str) -> None:
        now = datetime.now(KST)
        await self.db.execute(
            insert(PushToken)
            .values(user_id=user_id, token=token, updated_at=now)
            .on_conflict_do_update(index_elements=[PushToken.token], set_={"user_id": user_id, "updated_at": now})
        )
        await self.db.commit()

    # 7. 푸시 토큰 삭제 (로그아웃: 내 토큰만)
    async def delete_push_token(self, user_id: int, token: str) -> None:
        await self.db.execute(delete(PushToken).where(PushToken.user_id == user_id, PushToken.token == token))
        await self.db.commit()

    # 8. 푸시 스케줄러 lock (트랜잭션이 끝나면 풀린다)
    async def try_acquire_push_lock(self) -> bool:
        result = await self.db.execute(select(func.pg_try_advisory_xact_lock(PUSH_LOCK_KEY)))
        return bool(result.scalar())

    # 9. 아직 푸시하지 않은 알림 (sent_at 없음, since 이후 생성, 위기 알림 제외, 오래된 순)
    async def find_unsent(self, since: datetime, limit: int) -> list[Notification]:
        result = await self.db.execute(
            select(Notification)
            .where(
                Notification.sent_at.is_(None),
                Notification.created_at >= since,
                Notification.notification_type != NotificationType.CRISIS
            )
            .order_by(Notification.notification_id.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    # 10. 푸시 처리 시각 기록 + commit (lock도 풀린다)
    async def mark_sent(self, notification_ids: list[int], now: datetime) -> None:
        await self.db.execute(
            update(Notification).where(Notification.notification_id.in_(notification_ids)).values(sent_at=now)
        )
        await self.db.commit()

    # 11. 회원들의 푸시 토큰
    async def find_push_tokens(self, user_ids: list[int]) -> list[PushToken]:
        result = await self.db.execute(select(PushToken).where(PushToken.user_id.in_(user_ids)))
        return list(result.scalars().all())

    # 12. 더 쓸 수 없는 토큰 삭제 (앱 삭제·알림 권한 해제 등, Expo DeviceNotRegistered)
    async def delete_push_tokens(self, tokens: list[str]) -> None:
        await self.db.execute(delete(PushToken).where(PushToken.token.in_(tokens)))
        await self.db.commit()


# 주입 팩토리 메서드
def get_notification_repository(db: AsyncSession = Depends(get_postgresql_db)):
    return NotificationRepository(db)
