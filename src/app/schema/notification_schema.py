from pydantic import Field
from app.enums.notification_enum import NotificationType
from app.schema.common_schema import BaseDTO, PageResponseDTO
from app.schema.calendar_schema import KstDateTime


# 알림에 연결된 일정 (누르면 그 일정으로 이동)
class NotificationScheduleDTO(BaseDTO):
    schedule_id: int
    title: str
    start_at: KstDateTime


# 알림 1건 (목록 항목, 읽음 처리 응답)
class NotificationResponseDTO(BaseDTO):
    notification_id: int
    notification_type: NotificationType   # schedule·notice·system·request·appointment·chat (crisis는 안 나옴)
    title: str
    content: str | None = None
    created_at: KstDateTime
    read_at: KstDateTime | None = None     # null이면 안 읽음
    schedule: NotificationScheduleDTO | None = None  # 일정이 연결돼 있으면 (일정이 지워졌으면 null)
    request_id: int | None = None       # 관련 진료 요청 (누르면 요청 결과 화면 S7)
    appointment_id: int | None = None   # 관련 예약 (누르면 예약 상세 S9)


# 알림 목록 (페이지 + 안 읽은 개수)
class NotificationPageResponseDTO(PageResponseDTO[NotificationResponseDTO]):
    unread_count: int   # 위기 알림을 뺀 안 읽은 알림 전체 개수 (페이지와 무관)


# 모두 읽음 처리 결과 (POST /notifications/read-all)
class NotificationReadAllResponseDTO(BaseDTO):
    updated_count: int   # 이번에 읽음 처리한 개수
    unread_count: int    # 처리 후 남은 안 읽은 개수 (위기 알림 제외, 보통 0)


# 앱 푸시 토큰 등록·삭제 (PUT·DELETE /notifications/push-token)
class PushTokenDTO(BaseDTO):
    token: str = Field(pattern=r"^Expo(nent)?PushToken\[.+\]$", max_length=255)   # Expo 푸시 토큰
