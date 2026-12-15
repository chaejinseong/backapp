from datetime import datetime, timedelta, timezone
from sqlalchemy import BigInteger, String, DateTime, Identity, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

# PostgreSQL의 Base를 상속받아서 서버가 켜질 때 동기화시킨다.
from app.infrastructure.postgresql import Base

KST = timezone(timedelta(hours=9)) # UTC+9

# 앱 푸시 토큰 (Expo 푸시 토큰, 기기 1대 = 1행)
# - 같은 기기에서 다른 회원이 로그인하면 user_id를 그 회원으로 바꾼다. (token unique)
class PushToken(Base):
    __tablename__ = "push_tokens"

    push_token_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)  # 푸시 토큰 ID
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )  # 회원 ID
    token: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)  # Expo 푸시 토큰 (ExponentPushToken[...])
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(KST)
    )  # 마지막 등록 시각
