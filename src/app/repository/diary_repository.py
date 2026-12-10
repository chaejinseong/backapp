from datetime import date, datetime
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Depends
from app.infrastructure.postgresql import get_postgresql_db

# 모델, ORM
from app.models.diary_model import Diary, KST
from app.models.emotion_record_model import EmotionRecord
from app.models.user_model import User


# 마음 일기 DB 접근 (조회/저장만 담당, 비즈니스 규칙은 service에서 처리)
class DiaryRepository:

    # 생성자 주입
    def __init__(self, db: AsyncSession):
        self.db = db


    # 1. 일기 작성
    # - 같은 날짜에 삭제되지 않은 일기가 있으면 유니크 인덱스(uix_diaries_user_date_alive) 위반 -> rollback 후 다시 던진다.
    async def create_diary(self, user_id: int, diary_date: datetime, content: str) -> Diary:
        diary = Diary(user_id=user_id, diary_date=diary_date, content=content)
        self.db.add(diary)
        try:
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        await self.db.refresh(diary)
        return diary


    # 2. 일기 목록 - 삭제한 일기 제외, 기간(start 이상 end 미만) 선택
    async def find_diaries(
        self, user_id: int, offset: int, limit: int,
        start: datetime | None = None, end: datetime | None = None
    ) -> tuple[list[Diary], int]:
        conditions = [Diary.user_id == user_id, Diary.deleted_at.is_(None)]
        if start is not None:
            conditions.append(Diary.diary_date >= start)
        if end is not None:
            conditions.append(Diary.diary_date < end)

        total = await self.db.scalar(select(func.count()).select_from(Diary).where(*conditions))
        query = (
            select(Diary)
            .where(*conditions)
            .order_by(Diary.diary_date.desc(), Diary.diary_id.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all()), total or 0


    # 3. 일기 단건 조회 - 내 일기만, 삭제한 일기 제외
    async def find_diary(self, user_id: int, diary_id: int) -> Diary | None:
        query = select(Diary).where(
            Diary.diary_id == diary_id,
            Diary.user_id == user_id,
            Diary.deleted_at.is_(None)
        )
        result = await self.db.execute(query)
        return result.scalar_one_or_none()


    # 4. 일기 본문 수정 (updated_at은 모델의 onupdate가 채운다)
    async def update_content(self, diary: Diary, content: str) -> Diary:
        diary.content = content
        try:
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        await self.db.refresh(diary)
        return diary


    # 4-1. 일기 삭제 (소프트 삭제: deleted_at만 채운다)
    async def soft_delete(self, diary: Diary) -> None:
        diary.deleted_at = datetime.now(KST)
        try:
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise


    # 5. 해당 날짜들의 내 감정 기록 (삭제 제외)
    # - 환자 본인 화면이라 is_shared(의사 공유 여부)는 보지 않는다.
    async def find_emotion_records(self, user_id: int, dates: list[date]) -> list[EmotionRecord]:
        if not dates:
            return []

        query = select(EmotionRecord).where(
            EmotionRecord.user_id == user_id,
            EmotionRecord.deleted_at.is_(None),
            EmotionRecord.record_date.in_(dates)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())


    # 6. 닉네임 조회
    async def find_nickname(self, user_id: int) -> str | None:
        return await self.db.scalar(select(User.nickname).where(User.id == user_id))

    # 7. 일기 수 (= 도장 수) - 삭제한 일기 제외, 기간(start 이상 end 미만) 선택
    async def count_diaries(
        self, user_id: int, start: datetime | None = None, end: datetime | None = None
    ) -> int:
        conditions = [Diary.user_id == user_id, Diary.deleted_at.is_(None)]
        if start is not None:
            conditions.append(Diary.diary_date >= start)
        if end is not None:
            conditions.append(Diary.diary_date < end)

        total = await self.db.scalar(select(func.count()).select_from(Diary).where(*conditions))
        return total or 0



def get_diary_repository(db: AsyncSession = Depends(get_postgresql_db)) -> DiaryRepository:
    return DiaryRepository(db)
