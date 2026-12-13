from fastapi import APIRouter, Depends
from app.service.notification_service import get_notification_service, NotificationService
from app.schema.user_schema import UserClaimDTO
from app.schema.notification_schema import (
    NotificationResponseDTO,
    NotificationPageResponseDTO,
    NotificationReadAllResponseDTO,
    PushTokenDTO,
)
from app.schema.common_schema import ApiResponseDTO, PageRequestDTO
from app.dependencie.auth_dependency import get_current_user


# 알림 목록 (알림-01, 화면-03 홈·화면-18 알림 목록)
# - main.py에서 prefix="/notifications"로 등록한다.
# - 로그인한 사용자 본인의 알림만 다룬다. 위기 알림(crisis)은 여기에 나오지 않는다.
# - 목록 조회로는 읽음 처리하지 않는다. 알림을 열 때 POST /{id}/read를 부른다.
router = APIRouter()


# Swagger 문서용 공통 에러 응답
NOTIFICATION_NOT_FOUND = {
    "description": "알림 없음 (남의 알림·위기 알림 포함)",
    "content": {"application/json": {"example": {"detail": "알림이 존재하지 않습니다."}}}
}


# 1. 알림 목록
@router.get(
    "",
    summary="알림 목록 (최신순, 안 읽은 개수 포함)",
    response_model=ApiResponseDTO[NotificationPageResponseDTO]
)
async def get_notifications(
    page: PageRequestDTO = Depends(),
    current_user: UserClaimDTO = Depends(get_current_user),
    notification_service: NotificationService = Depends(get_notification_service)
):
    notifications = await notification_service.get_notifications(current_user.id, page.offset, page.limit)

    return ApiResponseDTO(
        success=True,
        message="알림 목록 조회 완료",
        data=notifications
    )


# 3. 모두 읽음 (S5): 본인의 안 읽은 알림 전체, 위기 알림은 건드리지 않는다
# - 경로가 한 단계("/read-all")라 "/{notification_id}/read"와 겹치지 않는다.
@router.post(
    "/read-all",
    summary="알림 모두 읽음 처리",
    response_model=ApiResponseDTO[NotificationReadAllResponseDTO]
)
async def read_all_notifications(
    current_user: UserClaimDTO = Depends(get_current_user),
    notification_service: NotificationService = Depends(get_notification_service)
):
    result = await notification_service.read_all(current_user.id)

    return ApiResponseDTO(
        success=True,
        message="알림 모두 읽음 처리 완료",
        data=result
    )


# 4. 앱 푸시 토큰 등록 (앱이 로그인·실행할 때, 같은 토큰이면 이 회원으로 바꾼다)
# - 등록하면 새 알림이 생길 때 앱 푸시로도 보낸다. (notification_service.run_notification_push_loop)
@router.put(
    "/push-token",
    summary="앱 푸시 토큰 등록",
    response_model=ApiResponseDTO
)
async def register_push_token(
    dto: PushTokenDTO,
    current_user: UserClaimDTO = Depends(get_current_user),
    notification_service: NotificationService = Depends(get_notification_service)
):
    await notification_service.register_push_token(current_user.id, dto)

    return ApiResponseDTO(
        success=True,
        message="푸시 토큰 등록 완료"
    )


# 5. 앱 푸시 토큰 삭제 (로그아웃할 때, 내 토큰이 아니거나 없으면 아무것도 하지 않는다)
@router.delete(
    "/push-token",
    summary="앱 푸시 토큰 삭제",
    response_model=ApiResponseDTO
)
async def delete_push_token(
    dto: PushTokenDTO,
    current_user: UserClaimDTO = Depends(get_current_user),
    notification_service: NotificationService = Depends(get_notification_service)
):
    await notification_service.delete_push_token(current_user.id, dto)

    return ApiResponseDTO(
        success=True,
        message="푸시 토큰 삭제 완료"
    )


# 2. 읽음 처리 (이미 읽었으면 처음 읽은 시각 그대로)
@router.post(
    "/{notification_id}/read",
    summary="알림 읽음 처리",
    response_model=ApiResponseDTO[NotificationResponseDTO],
    responses={404: NOTIFICATION_NOT_FOUND}
)
async def read_notification(
    notification_id: int,
    current_user: UserClaimDTO = Depends(get_current_user),
    notification_service: NotificationService = Depends(get_notification_service)
):
    notification = await notification_service.read_notification(current_user.id, notification_id)

    return ApiResponseDTO(
        success=True,
        message="알림 읽음 처리 완료",
        data=notification
    )
