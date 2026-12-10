from typing import Annotated
from fastapi import APIRouter, Depends, Path, Query, status
from app.service.diary_service import get_diary_service, DiaryService
from app.schema.user_schema import UserClaimDTO
from app.schema.common_schema import ApiResponseDTO, PageRequestDTO, PageResponseDTO
from app.schema.diary_schema import (
    DiaryCreateDTO, DiaryUpdateDTO, DiaryResponseDTO,
    DiaryCreateResponseDTO, DiaryItemResponseDTO, DiaryHomeResponseDTO
)
from app.dependencie.auth_dependency import get_current_user


router = APIRouter()

# 일기 ID: DB의 BigInteger 범위를 벗어나면 422 (그대로 조회하면 500)
DiaryId = Annotated[int, Path(ge=1, le=2**63 - 1)]


# 일기 쓰기
@router.post(
    "",
    summary="마음 일기 작성",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponseDTO[DiaryCreateResponseDTO]
)
async def create_diary(
    dto: DiaryCreateDTO,
    current_user: UserClaimDTO = Depends(get_current_user),
    service: DiaryService = Depends(get_diary_service)
):
    data = await service.create_diary(current_user.id, dto)
    return ApiResponseDTO(success=True, message="일기 작성 완료", data=data)


# 일기 목록 (최신 날짜순)
@router.get(
    "",
    summary="마음 일기 목록",
    response_model=ApiResponseDTO[PageResponseDTO[DiaryItemResponseDTO]]
)
async def get_diaries(
    month: str | None = Query(default=None, description="YYYY-MM 형식, 없으면 전체"),
    page: PageRequestDTO = Depends(),
    current_user: UserClaimDTO = Depends(get_current_user),
    service: DiaryService = Depends(get_diary_service)
):
    data = await service.get_diaries(current_user.id, page, month)
    return ApiResponseDTO(success=True, message="일기 목록 조회 완료", data=data)


# 일기 화면 ("/{diary_id}"보다 먼저 선언해야 한다)
@router.get(
    "/home",
    summary="마음 일기 화면",
    response_model=ApiResponseDTO[DiaryHomeResponseDTO]
)
async def get_diary_home(
    current_user: UserClaimDTO = Depends(get_current_user),
    service: DiaryService = Depends(get_diary_service)
):
    data = await service.get_home(current_user.id)
    return ApiResponseDTO(success=True, message="일기 화면 조회 완료", data=data)


# 일기 상세
@router.get(
    "/{diary_id}",
    summary="마음 일기 상세",
    response_model=ApiResponseDTO[DiaryResponseDTO]
)
async def get_diary(
    diary_id: DiaryId,
    current_user: UserClaimDTO = Depends(get_current_user),
    service: DiaryService = Depends(get_diary_service)
):
    data = await service.get_diary(current_user.id, diary_id)
    return ApiResponseDTO(success=True, message="일기 조회 완료", data=data)


# 일기 수정 (내용만, 일기 날짜로부터 7일까지)
@router.patch(
    "/{diary_id}",
    summary="마음 일기 수정",
    response_model=ApiResponseDTO[DiaryResponseDTO]
)
async def update_diary(
    diary_id: DiaryId,
    dto: DiaryUpdateDTO,
    current_user: UserClaimDTO = Depends(get_current_user),
    service: DiaryService = Depends(get_diary_service)
):
    data = await service.update_diary(current_user.id, diary_id, dto)
    return ApiResponseDTO(success=True, message="일기 수정 완료", data=data)

# 일기 삭제 (소프트 삭제: 지운 시각만 남기고 목록·상세·캘린더에서 뺀다)
@router.delete(
    "/{diary_id}",
    summary="마음 일기 삭제",
    response_model=ApiResponseDTO
)
async def delete_diary(
    diary_id: DiaryId,
    current_user: UserClaimDTO = Depends(get_current_user),
    service: DiaryService = Depends(get_diary_service)
):
    await service.delete_diary(current_user.id, diary_id)
    return ApiResponseDTO(success=True, message="일기 삭제 완료")
