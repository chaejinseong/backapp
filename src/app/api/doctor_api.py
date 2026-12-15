from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, status
from app.service.doctor_service import get_doctor_service, DoctorService
from app.schema.user_schema import UserClaimDTO
from app.schema.doctor_schema import (
    DoctorMeResponseDTO,
    DashboardSummaryResponseDTO,
    DashboardStatsResponseDTO,
    RoomResponseDTO,
    DoctorPatientResponseDTO,
    DoctorPatientProfileResponseDTO,
    DoctorAppointmentResponseDTO,
    RiskEventResponseDTO,
    CalendarResponseDTO,
    AssessmentTrendResponseDTO,
    ChatRecordResponseDTO,
    DoctorDiaryResponseDTO,
    ChatSessionDetailResponseDTO,
    ChatChecklistResponseDTO,
    RiskEventDetailResponseDTO,
    RiskEventActionCreateDTO,
    EmotionReportResponseDTO,
    IntakeResultResponseDTO,
    PatientAppointmentsResponseDTO,
    AppointmentDetailResponseDTO,
    AppointmentCreateDTO,
    AppointmentRescheduleDTO,
    AppointmentCancelDTO,
    AppointmentStatusUpdateDTO,
)
from app.schema.common_schema import ApiResponseDTO, PageRequestDTO, PageResponseDTO
from app.enums.risk_event_enum import RiskEventStatus
from app.enums.common_enum import Instrument
from app.dependencie.auth_dependency import get_current_doctor
from app.util.api_doc_util import error_example


# 의사 메인 (Figma: Doctormanagechart, API 명세 F-02)
# - main.py에서 prefix="/doctor"로 등록한다.
# - 1단계: 환자 선택과 상관없는 위젯 (요약 바, 진료실, 환자 목록, 오늘 예약, 위험 알림, 월 캘린더)
# - 2단계: 왼쪽에서 환자를 고르면 바뀌는 위젯 (경과 그래프, AI 상담 기록)
#   프론트는 고른 patientId만 바꿔서 같은 API를 다시 부르면 된다.
router = APIRouter()


NOT_DOCTOR = error_example("의사가 아님", "get_current_doctor 의사만 사용할 수 있습니다.")
NOT_IN_CHARGE = error_example("의사가 아니거나 담당 환자가 아님", "담당 환자가 아닙니다.")

# YYYY-MM (월 캘린더, 환자별 예약)
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


# 0. 내 정보 (사이드바)
@router.get(
    "/me",
    summary="내 정보 (사이드바: 이름·진료과·병원)",
    response_model=ApiResponseDTO[DoctorMeResponseDTO],
    responses={
        403: NOT_DOCTOR,
        404: error_example("의사 프로필 없음", "의사 프로필이 없습니다.")
    }
)
async def get_me(
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    me = await doctor_service.get_me(current_doctor.id)

    return ApiResponseDTO(
        success=True,
        message="내 정보 조회 완료",
        data=me
    )


# 1. 상단 요약 바
@router.get(
    "/dashboard/summary",
    summary="오늘 요약 (예약·완료·대기·위험 알림 수)",
    response_model=ApiResponseDTO[DashboardSummaryResponseDTO],
    responses={403: NOT_DOCTOR}
)
async def get_dashboard_summary(
    date: date | None = Query(default=None, description="기준 날짜 (없으면 오늘, KST)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    summary = await doctor_service.get_dashboard_summary(current_doctor.id, date)

    return ApiResponseDTO(
        success=True,
        message="오늘 요약 조회 완료",
        data=summary
    )


# 1-1. 의사 메인 통계
@router.get(
    "/dashboard/stats",
    summary="의사 메인 통계 (담당 환자 수·성별·연령대·주간 진료·위험도 분포·PHQ-9 변화·중증도)",
    response_model=ApiResponseDTO[DashboardStatsResponseDTO],
    responses={403: NOT_DOCTOR}
)
async def get_dashboard_stats(
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    stats = await doctor_service.get_dashboard_stats(current_doctor.id)

    return ApiResponseDTO(
        success=True,
        message="의사 메인 통계 조회 완료",
        data=stats
    )


# 2. 진료실 목록
@router.get(
    "/rooms",
    summary="진료실 목록 (내 소속 병원)",
    response_model=ApiResponseDTO[list[RoomResponseDTO]],
    responses={
        403: NOT_DOCTOR,
        404: error_example("의사 프로필 없음", "의사 프로필이 없습니다.")
    }
)
async def get_rooms(
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    rooms = await doctor_service.get_rooms(current_doctor.id)

    return ApiResponseDTO(
        success=True,
        message="진료실 목록 조회 완료",
        data=rooms
    )


# 3. 환자 목록·검색 (의사-01)
# - 담당 중인 환자만, 위험도 높은 순
@router.get(
    "/patients",
    summary="담당 환자 목록·검색",
    response_model=ApiResponseDTO[list[DoctorPatientResponseDTO]],
    responses={403: NOT_DOCTOR}
)
async def get_patients(
    tab: Literal["all", "waiting", "booked"] = Query(default="all", description="all: 전체 / waiting: 대기 / booked: 예약"),
    date: date | None = Query(default=None, description="예약 기준 날짜 (없으면 오늘, KST)"),
    q: str | None = Query(default=None, max_length=50, description="환자 이름 또는 내 병원 차트번호 검색 (부분 일치)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    patients = await doctor_service.get_patients(current_doctor.id, tab, date, q)

    return ApiResponseDTO(
        success=True,
        message="담당 환자 목록 조회 완료",
        data=patients
    )


# 3-1. 환자 1명 조회 (상세 헤더)
# - 이름·성별·생년월일, 내 병원 차트번호·진료 완료 횟수(재진 N회차)·첫 진료일, 확인 안 한 알림 중 최고 위험도
# - 담당이 아니면(없는 환자 id 포함) 403, 담당 관계는 남았는데 탈퇴한 환자면 404
@router.get(
    "/patients/{patient_id}",
    summary="환자 1명 조회 (상세 헤더)",
    response_model=ApiResponseDTO[DoctorPatientProfileResponseDTO],
    responses={
        403: NOT_IN_CHARGE,
        404: error_example("환자 없음 (탈퇴)", "환자가 존재하지 않습니다.")
    }
)
async def get_patient_profile(
    patient_id: int,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    profile = await doctor_service.get_patient_profile(current_doctor.id, patient_id)

    return ApiResponseDTO(
        success=True,
        message="환자 조회 완료",
        data=profile
    )


# 4. 오늘 예약 일정 / 월 예약 목록 (month, 취소 포함)
@router.get(
    "/appointments",
    summary="예약 일정 (date: 그날, 취소 제외 / month: 그 달, 취소 포함)",
    response_model=ApiResponseDTO[list[DoctorAppointmentResponseDTO]],
    responses={
        403: NOT_DOCTOR,
        422: error_example("date와 month를 같이 보냄", "date와 month는 같이 보낼 수 없습니다.")
    }
)
async def get_appointments(
    date: date | None = Query(default=None, description="날짜 (없으면 오늘, KST)"),
    month: str | None = Query(default=None, pattern=MONTH_PATTERN, description="YYYY-MM (주면 그 달 전체, 취소 포함)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    if date and month:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date와 month는 같이 보낼 수 없습니다."
        )

    appointments = await doctor_service.get_appointments(current_doctor.id, date, month)

    return ApiResponseDTO(
        success=True,
        message="예약 일정 조회 완료",
        data=appointments
    )


# 4-1. 기간 예약 (일정 관리 월·주 달력)
# - 라우트 순서: "/appointments/{appointment_id}"(int)보다 먼저 등록한다.
@router.get(
    "/appointments/range",
    summary="기간 예약 (취소 포함, 최대 42일)",
    response_model=ApiResponseDTO[list[DoctorAppointmentResponseDTO]],
    responses={
        400: error_example("기간 오류", "기간은 시작일부터 42일 안이어야 합니다."),
        403: NOT_DOCTOR
    }
)
async def get_appointments_in_range(
    start: date = Query(description="시작 날짜 (포함, KST)"),
    end: date = Query(description="끝 날짜 (포함, KST)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    appointments = await doctor_service.get_appointments_in_range(current_doctor.id, start, end)

    return ApiResponseDTO(
        success=True,
        message="기간 예약 조회 완료",
        data=appointments
    )


# 5. 위험 환자 알림
@router.get(
    "/risk-events",
    summary="위험 환자 알림 목록",
    response_model=ApiResponseDTO[list[RiskEventResponseDTO]],
    responses={403: NOT_DOCTOR}
)
async def get_risk_events(
    status: RiskEventStatus | Literal["all"] = Query(
        default=RiskEventStatus.OPEN, description="open: 확인 전 / on_hold: 보류 / reviewed: 확인함 / escalated: 상향 / all: 전체"
    ),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    events = await doctor_service.get_risk_events(current_doctor.id, status)

    return ApiResponseDTO(
        success=True,
        message="위험 알림 조회 완료",
        data=events
    )


# 6. 위험 알림 확인 ("확인" 버튼)
@router.post(
    "/risk-events/{event_id}/review",
    summary="위험 알림 확인",
    response_model=ApiResponseDTO[RiskEventResponseDTO],
    responses={
        403: NOT_IN_CHARGE,
        404: error_example("알림 없음", "위험 알림이 존재하지 않습니다."),
        409: error_example("이미 확인한 알림", "확인 전(open)·보류(on_hold) 알림만 확인할 수 있습니다.")
    }
)
async def review_risk_event(
    event_id: int,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    event = await doctor_service.review_risk_event(current_doctor.id, event_id)

    return ApiResponseDTO(
        success=True,
        message="위험 알림 확인 완료",
        data=event
    )


# 7. 월 캘린더
@router.get(
    "/calendar",
    summary="월 캘린더 (날짜별 진료·검사 수)",
    response_model=ApiResponseDTO[CalendarResponseDTO],
    responses={403: NOT_DOCTOR}
)
async def get_calendar(
    month: str | None = Query(default=None, pattern=MONTH_PATTERN, description="YYYY-MM (없으면 이번 달)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    calendar = await doctor_service.get_calendar(current_doctor.id, month)

    return ApiResponseDTO(
        success=True,
        message="월 캘린더 조회 완료",
        data=calendar
    )


# ===== 2단계: 환자를 고르면 바뀌는 위젯 (담당 환자만) =====

# 8. 경과 그래프 (의사-02·03)
@router.get(
    "/patients/{patient_id}/assessments",
    summary="경과 그래프 (척도 점수 추이)",
    response_model=ApiResponseDTO[AssessmentTrendResponseDTO],
    responses={403: NOT_IN_CHARGE}
)
async def get_assessment_trend(
    patient_id: int,
    instrument: Instrument = Query(default=Instrument.PHQ9, description="척도 (phq9·gad7·isi·bdi2)"),
    months: int = Query(default=3, ge=1, le=12, description="최근 몇 개월"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    trend = await doctor_service.get_assessment_trend(current_doctor.id, patient_id, instrument, months)

    return ApiResponseDTO(
        success=True,
        message="경과 그래프 조회 완료",
        data=trend
    )


# 9. AI 상담 기록 위젯 (의사-04·05)
# - 'AI 소견서' 탭은 Figma에 내용이 없어 API를 만들지 않았다. (의사웹-09)
@router.get(
    "/patients/{patient_id}/records",
    summary="AI 상담 기록 위젯 (최근 세션)",
    response_model=ApiResponseDTO[list[ChatRecordResponseDTO]],
    responses={403: NOT_IN_CHARGE}
)
async def get_records(
    patient_id: int,
    limit: int = Query(default=4, ge=1, le=20, description="가져올 개수 (위젯은 4개, 전체는 상담 내역 팝업)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    records = await doctor_service.get_records(current_doctor.id, patient_id, limit)

    return ApiResponseDTO(
        success=True,
        message="AI 상담 기록 조회 완료",
        data=records
    )


# 9-1. 환자 마음 일기 (환자가 '의료진 제공'에 동의했을 때만 모든 일기, 최신 날짜순)
@router.get(
    "/patients/{patient_id}/diaries",
    summary="환자 마음 일기 목록",
    response_model=ApiResponseDTO[PageResponseDTO[DoctorDiaryResponseDTO]],
    responses={
        403: error_example(
            "담당 환자가 아니거나 의료진 제공 동의 없음", "환자가 마음 일기 의료진 제공에 동의하지 않았습니다."
        )
    }
)
async def get_diaries(
    patient_id: int,
    page: PageRequestDTO = Depends(),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    diaries = await doctor_service.get_diaries(current_doctor.id, patient_id, page.offset, page.limit)

    return ApiResponseDTO(
        success=True,
        message="환자 마음 일기 조회 완료",
        data=diaries
    )


# ===== F-06 AI 상담 내역 팝업 (Figma: Doctor_detailCounsil, 의사-04·05) =====

# 10. 상담 세션 목록
@router.get(
    "/patients/{patient_id}/chat-sessions",
    summary="상담 세션 목록 (상담 내역 팝업)",
    response_model=ApiResponseDTO[PageResponseDTO[ChatRecordResponseDTO]],
    responses={403: NOT_IN_CHARGE}
)
async def get_chat_sessions(
    patient_id: int,
    page: PageRequestDTO = Depends(),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    sessions = await doctor_service.get_chat_sessions(current_doctor.id, patient_id, page.offset, page.limit)

    return ApiResponseDTO(
        success=True,
        message="상담 세션 목록 조회 완료",
        data=sessions
    )


# 11. 상담 세션 상세
@router.get(
    "/chat-sessions/{session_id}",
    summary="상담 세션 상세 (요약·감정 변화·대화 전문)",
    response_model=ApiResponseDTO[ChatSessionDetailResponseDTO],
    responses={
        403: NOT_IN_CHARGE,
        404: error_example("세션 없음", "상담 세션이 존재하지 않습니다.")
    }
)
async def get_chat_session_detail(
    session_id: int,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    detail = await doctor_service.get_chat_session_detail(current_doctor.id, session_id)

    return ApiResponseDTO(
        success=True,
        message="상담 세션 상세 조회 완료",
        data=detail
    )


# 11-1. 상담 세션 체크리스트
@router.get(
    "/chat-sessions/{session_id}/checklist",
    summary="상담 세션 체크리스트 (항목별 상태·답·척도 점수·근거 메시지)",
    response_model=ApiResponseDTO[list[ChatChecklistResponseDTO]],
    responses={
        403: NOT_IN_CHARGE,
        404: error_example("세션 없음", "상담 세션이 존재하지 않습니다.")
    }
)
async def get_chat_session_checklist(
    session_id: int,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    checklist = await doctor_service.get_chat_session_checklist(current_doctor.id, session_id)

    return ApiResponseDTO(
        success=True,
        message="상담 세션 체크리스트 조회 완료",
        data=checklist
    )


# ===== F-05 위험 감지 상세 팝업 (Figma: Doctor_detailRisk, 의사-06·07) =====

RISK_NOT_FOUND = error_example("알림 없음", "위험 알림이 존재하지 않습니다.")


# 12. 환자별 감지 목록
@router.get(
    "/patients/{patient_id}/risk-events",
    summary="환자별 위험 감지 목록",
    response_model=ApiResponseDTO[list[RiskEventResponseDTO]],
    responses={403: NOT_IN_CHARGE}
)
async def get_patient_risk_events(
    patient_id: int,
    days: int = Query(default=30, ge=1, le=365, description="최근 며칠 (오늘 포함)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    events = await doctor_service.get_patient_risk_events(current_doctor.id, patient_id, days)

    return ApiResponseDTO(
        success=True,
        message="위험 감지 목록 조회 완료",
        data=events
    )


# 13. 감지 상세
@router.get(
    "/risk-events/{event_id}",
    summary="위험 감지 상세 (앞뒤 대화·걸린 단어·조치 이력)",
    response_model=ApiResponseDTO[RiskEventDetailResponseDTO],
    responses={403: NOT_IN_CHARGE, 404: RISK_NOT_FOUND}
)
async def get_risk_event_detail(
    event_id: int,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    detail = await doctor_service.get_risk_event_detail(current_doctor.id, event_id)

    return ApiResponseDTO(
        success=True,
        message="위험 감지 상세 조회 완료",
        data=detail
    )


# 14. 조치 기록 추가
# - 응답은 갱신된 감지 상세 (상태·조치 이력을 팝업에 바로 다시 그릴 수 있게)
@router.post(
    "/risk-events/{event_id}/actions",
    summary="위험 조치 기록 추가 (note·hold·escalate)",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponseDTO[RiskEventDetailResponseDTO],
    responses={
        403: NOT_IN_CHARGE,
        404: RISK_NOT_FOUND,
        409: error_example("지금 상태에서 할 수 없는 조치", "지금 상태에서는 escalate 조치를 할 수 없습니다.")
    }
)
async def add_risk_action(
    event_id: int,
    action: RiskEventActionCreateDTO,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    detail = await doctor_service.add_risk_action(current_doctor.id, event_id, action)

    return ApiResponseDTO(
        success=True,
        message="조치 기록 추가 완료",
        data=detail
    )


# ===== F-04 감정 그래프 팝업 (Figma: Doctor_detailmind) =====

# 15. 감정 리포트
@router.get(
    "/patients/{patient_id}/emotion-report",
    summary="감정 리포트 (요약·일별 기분·주별 감정 비율·키워드·시간대)",
    response_model=ApiResponseDTO[EmotionReportResponseDTO],
    responses={403: NOT_IN_CHARGE}
)
async def get_emotion_report(
    patient_id: int,
    period: Literal["week", "month", "3months"] = Query(default="week", description="week: 7일 / month: 28일(4주) / 3months: 84일(12주)"),
    start: date | None = Query(default=None, alias="from", description="기간 첫날 (없으면 오늘로 끝나는 기간)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    report = await doctor_service.get_emotion_report(current_doctor.id, patient_id, period, start)

    return ApiResponseDTO(
        success=True,
        message="감정 리포트 조회 완료",
        data=report
    )


# ===== F-03 설문조사 결과 팝업 (Figma: Doctor_detailsurvey) =====

# 16. 사전 문진 결과
@router.get(
    "/patients/{patient_id}/intake",
    summary="사전 문진 결과 (척도 점수·문항별 응답·주호소)",
    response_model=ApiResponseDTO[IntakeResultResponseDTO],
    responses={
        403: NOT_IN_CHARGE,
        404: error_example("문진 없음", "사전 문진 결과가 없습니다.")
    }
)
async def get_intake_result(
    patient_id: int,
    session_id: int | None = Query(default=None, alias="sessionId", description="문진 세션 id (없으면 가장 최근 문진)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    result = await doctor_service.get_intake_result(current_doctor.id, patient_id, session_id)

    return ApiResponseDTO(
        success=True,
        message="사전 문진 결과 조회 완료",
        data=result
    )


# ===== F-07 예약 일정 팝업 (Figma: Doctor_DetailReservation) =====

NOT_MINE = error_example("의사가 아니거나 내 예약·담당 환자가 아님", "내 예약만 바꿀 수 있습니다.")
APPOINTMENT_NOT_FOUND = error_example("예약 없음", "예약이 존재하지 않습니다.")


# 17. 환자별 예약
@router.get(
    "/patients/{patient_id}/appointments",
    summary="환자별 예약 (월, 없으면 전체) + 변경·취소·노쇼 횟수",
    response_model=ApiResponseDTO[PatientAppointmentsResponseDTO],
    responses={403: NOT_IN_CHARGE}
)
async def get_patient_appointments(
    patient_id: int,
    month: str | None = Query(default=None, pattern=MONTH_PATTERN, description="YYYY-MM (없으면 전체 기간, 12-09 결정 E1)"),
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    appointments = await doctor_service.get_patient_appointments(current_doctor.id, patient_id, month)

    return ApiResponseDTO(
        success=True,
        message="환자 예약 조회 완료",
        data=appointments
    )


# 18. 예약 추가
@router.post(
    "/appointments",
    summary="예약 추가 (환자·의사 캘린더 일정도 함께 생성)",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponseDTO[AppointmentDetailResponseDTO],
    responses={
        400: error_example("시간·진료실 오류", "지난 시각으로는 예약할 수 없습니다."),
        403: NOT_IN_CHARGE,
        404: error_example("의사 프로필 없음", "의사 프로필이 없습니다."),
        409: {
            "description": "시간 겹침(같은 의사·진료실·환자) / 진료 요청이 연결된 환자 (12-09 결정 D6)",
            "content": {"application/json": {"examples": {
                "시간 겹침": {"value": {"detail": "같은 시간에 다른 예약이 있습니다."}},
                "진료 요청 연결됨": {"value": {"detail": "진료 요청이 연결된 환자예요. 진료 요청 화면에서 예약을 확정해 주세요."}},
            }}}
        }
    }
)
async def create_appointment(
    request: AppointmentCreateDTO,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    appointment = await doctor_service.create_appointment(current_doctor.id, request)

    return ApiResponseDTO(
        success=True,
        message="예약 추가 완료",
        data=appointment
    )


# 18-1. 예약 1건 (변경 이력 포함)
@router.get(
    "/appointments/{appointment_id}",
    summary="예약 1건 조회 (변경 이력 포함)",
    response_model=ApiResponseDTO[AppointmentDetailResponseDTO],
    responses={
        403: NOT_MINE,
        404: APPOINTMENT_NOT_FOUND
    }
)
async def get_appointment(
    appointment_id: int,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    appointment = await doctor_service.get_appointment(current_doctor.id, appointment_id)

    return ApiResponseDTO(
        success=True,
        message="예약 조회 완료",
        data=appointment
    )


# 19. 일정 변경
@router.put(
    "/appointments/{appointment_id}",
    summary="예약 일정 변경 (변경 이력 기록, 캘린더 일정 이동)",
    response_model=ApiResponseDTO[AppointmentDetailResponseDTO],
    responses={
        400: error_example("시간 오류", "지난 시각으로는 예약할 수 없습니다."),
        403: NOT_MINE,
        404: APPOINTMENT_NOT_FOUND,
        409: error_example("겹침·바꿀 수 없는 상태", "같은 시간에 다른 예약이 있습니다.")
    }
)
async def reschedule_appointment(
    appointment_id: int,
    request: AppointmentRescheduleDTO,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    appointment = await doctor_service.reschedule_appointment(current_doctor.id, appointment_id, request)

    return ApiResponseDTO(
        success=True,
        message="일정 변경 완료",
        data=appointment
    )


# 20. 예약 취소
@router.post(
    "/appointments/{appointment_id}/cancel",
    summary="예약 취소 (변경 이력 기록, 캘린더 일정 삭제)",
    response_model=ApiResponseDTO[AppointmentDetailResponseDTO],
    responses={
        403: NOT_MINE,
        404: APPOINTMENT_NOT_FOUND,
        409: error_example("취소할 수 없는 상태", "예약됨·대기 중인 예약만 취소할 수 있습니다.")
    }
)
async def cancel_appointment(
    appointment_id: int,
    request: AppointmentCancelDTO,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    appointment = await doctor_service.cancel_appointment(current_doctor.id, appointment_id, request)

    return ApiResponseDTO(
        success=True,
        message="예약 취소 완료",
        data=appointment
    )


# 21. 진료 상태 변경
@router.put(
    "/appointments/{appointment_id}/status",
    summary="진료 상태 변경 (waiting·in_progress·completed·no_show)",
    response_model=ApiResponseDTO[AppointmentDetailResponseDTO],
    responses={
        403: NOT_MINE,
        404: APPOINTMENT_NOT_FOUND,
        409: error_example("바꿀 수 없는 상태", "지금 상태에서는 completed(으)로 바꿀 수 없습니다.")
    }
)
async def update_appointment_status(
    appointment_id: int,
    request: AppointmentStatusUpdateDTO,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    doctor_service: DoctorService = Depends(get_doctor_service)
):
    appointment = await doctor_service.update_appointment_status(current_doctor.id, appointment_id, request)

    return ApiResponseDTO(
        success=True,
        message="진료 상태 변경 완료",
        data=appointment
    )
