from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from app.enums.chat_session_enum import ChatSessionStatus
from app.service.llm_service import get_llm_service, run_session_summary, LlmService
from app.schema.user_schema import UserClaimDTO
from app.schema.llm_schema import (
    ScheduledSessionCreateDTO,
    SendMessageRequestDTO,
    ChatSessionResponseDTO,
    MainSessionResponseDTO,
    PastSessionResponseDTO,
    MessageListResponseDTO,
    MessageResponseDTO,
    SendMessageResponseDTO,
)
from app.schema.common_schema import ApiResponseDTO
from app.dependencie.auth_dependency import get_current_user, get_current_doctor
from app.dependencie.rate_limit_dependency import rate_limit, RATE_LIMITED_RESPONSE
from app.dependencie.consent_dependency import require_consents
from app.enums.consent_enum import ConsentType
from app.util.api_doc_util import error_example


# AI 상담(LLM) API
# - router: 환자용. main.py에서 prefix="/chat"으로 등록한다. (인증: get_current_user)
# - doctor_router: 의사용. main.py에서 prefix="/doctor"로 등록한다. (인증: get_current_doctor)
# - 종료 버튼은 없다. 프론트는 상담 화면을 떠날 때 POST /chat/sessions/{session_id}/end로 이탈을 통지한다.
router = APIRouter()
doctor_router = APIRouter()


SESSION_NOT_FOUND = error_example("세션이 없거나 본인 세션이 아님", "세션이 존재하지 않습니다.")
NOT_STARTABLE = error_example("시작할 수 없는 상태이거나 이미 진행 중인 세션이 있음", "이미 진행 중인 세션이 있습니다.")
NOT_ACCESS_TIME = error_example("접속 시간이 아니거나 마감이 지남", "접속 가능 시간이 지났습니다.")
NOT_ACTIVE = error_example("진행 중인 세션이 아니거나 이미 처리 중인 메시지", "진행 중인 세션이 아닙니다.")
LLM_FAILED = error_example("LLM 답변 생성 실패 (재시도 포함)", "llm답변 오류!")
NOT_IN_CHARGE = error_example("의사가 아니거나 담당 환자가 아님", "담당 환자가 아닙니다.")
INVALID_CHECKLIST = error_example("체크리스트 항목 오류", "존재하지 않거나 사용할 수 없는 체크리스트 항목이 포함되어 있습니다.")
PERIOD_OVERLAP = error_example("기존 세션과 접속 기간이 겹침", "해당 환자의 다른 세션과 접속 기간이 겹칩니다.")
AI_CONSENT_REQUIRED = error_example(
    "AI 분석·국외 이전 동의 없음",
    "CONSENT_REQUIRED AI 분석 (일기·상담 대화), 국외 이전 (해외 AI API로 일기·상담 대화 전송) 동의가 필요합니다."
)

# 상담 대화는 app/llm_call/llm_call.py에서 해외 AI API(anthropic)를 호출하므로
# AI 분석 + 국외 이전 동의가 있어야 세션을 시작하고 메시지를 보낼 수 있다.
# (조회·이탈 종료는 동의를 철회한 뒤에도 할 수 있도록 막지 않는다)
CHAT_CONSENTS = require_consents(ConsentType.AI_ANALYSIS, ConsentType.OVERSEAS_TRANSFER)

# 레이트 리밋 (회원별). 메시지 1건마다 해외 AI API를 부르므로 비용·남용을 막는다.
# - 메시지: 답변을 기다린 뒤 다음 메시지를 보내므로 정상 사용은 1분에 몇 건이다.
# - 시작·종료: 한 카운터를 나눠 쓴다. 화면에 들어오고 나갈 때 한 번씩이다.
CHAT_MESSAGE_LIMIT = rate_limit("chat_message", 20, 60)
CHAT_SESSION_LIMIT = rate_limit("chat_session", 10, 60)


# ============================================================
# 환자용 (prefix="/chat")
# ============================================================

# 1. 상담 메인: 진행 중 세션, 없으면 가장 가까운 예정 세션 (없으면 data=null)
@router.get(
    "/sessions/main",
    summary="상담 메인 세션 조회",
    response_model=ApiResponseDTO[MainSessionResponseDTO | None]
)
async def get_main_session(
    current_user: UserClaimDTO = Depends(get_current_user),
    llm_service: LlmService = Depends(get_llm_service)
):
    session = await llm_service.get_main_session(current_user.id)

    return ApiResponseDTO(
        success=True,
        message="상담 메인 세션 조회 완료" if session else "예정된 상담 세션이 없습니다.",
        data=session
    )


# 1-1. 이전 상담 목록: 시작한 적 있고 끝난 세션 (ended, abandoned), 최근에 시작한 순 (없으면 data=[])
# - 상세보기의 대화 내용은 GET /chat/sessions/{session_id}/messages로 조회한다.
# TODO: 세션이 많아지면 페이지네이션 추가 검토
@router.get(
    "/sessions/history",
    summary="이전 상담 목록 조회",
    response_model=ApiResponseDTO[list[PastSessionResponseDTO]]
)
async def get_past_sessions(
    current_user: UserClaimDTO = Depends(get_current_user),
    llm_service: LlmService = Depends(get_llm_service)
):
    sessions = await llm_service.get_past_sessions(current_user.id)

    return ApiResponseDTO(
        success=True,
        message="이전 상담 목록 조회 완료",
        data=sessions
    )


# 2. 세션 시작 (SCHEDULED -> ACTIVE). 접속 시간(scheduled_at ~ expires_at)은 이때 한 번만 검증
@router.post(
    "/sessions/{session_id}/start",
    summary="상담 세션 시작",
    response_model=ApiResponseDTO[ChatSessionResponseDTO],
    responses={400: NOT_ACCESS_TIME, 403: AI_CONSENT_REQUIRED, 404: SESSION_NOT_FOUND, 409: NOT_STARTABLE, 429: RATE_LIMITED_RESPONSE},
    dependencies=[Depends(CHAT_CONSENTS), Depends(CHAT_SESSION_LIMIT)]
)
async def start_session(
    session_id: int,
    background_tasks: BackgroundTasks,
    current_user: UserClaimDTO = Depends(get_current_user),
    llm_service: LlmService = Depends(get_llm_service)
):
    session, summary_session_ids = await llm_service.start_session(current_user.id, session_id)

    # 시작 전에 자동 종료한 이전 세션(마감 지난 ACTIVE)의 사후요약은 응답을 보낸 뒤 만든다.
    for summary_session_id in summary_session_ids:
        background_tasks.add_task(run_session_summary, summary_session_id)

    return ApiResponseDTO(
        success=True,
        message="상담 세션 시작",
        data=session
    )


# 2-2. 세션 첫 인사 (AI가 먼저 말을 건다)
# - start 직후, 또는 재접속했는데 대화가 비어 있을 때 호출한다. 응답이 올 때까지 입력 중 표시를 보여 준다.
# - 여러 번 불러도 결과가 같다: 이미 AI 인사가 있으면 그것을, 사용자가 먼저 말했으면 data=null을 돌려준다.
# - LLM이 실패해도 502를 내지 않고 세션 종류별 고정 인사를 저장해 돌려준다.
@router.post(
    "/sessions/{session_id}/opening",
    summary="상담 세션 첫 인사",
    response_model=ApiResponseDTO[MessageResponseDTO | None],
    responses={403: AI_CONSENT_REQUIRED, 404: SESSION_NOT_FOUND, 409: NOT_ACTIVE, 429: RATE_LIMITED_RESPONSE},
    dependencies=[Depends(CHAT_CONSENTS), Depends(CHAT_SESSION_LIMIT)]
)
async def create_opening(
    session_id: int,
    current_user: UserClaimDTO = Depends(get_current_user),
    llm_service: LlmService = Depends(get_llm_service)
):
    message = await llm_service.create_opening(current_user.id, session_id)

    return ApiResponseDTO(
        success=True,
        message="첫 인사 완료",
        data=message
    )


# 2-1. 세션 이탈 종료 (프론트가 상담 화면을 떠날 때 통지. ACTIVE -> ENDED, end_reason=user)
# - 이미 종료된 세션이면 바꾸지 않고 현재 상태를 돌려준다. (두 번 보내도 안전)
# - 본문이 없으므로 페이지를 닫을 때 navigator.sendBeacon이나 fetch(keepalive: true)로 보낼 수 있다.
@router.post(
    "/sessions/{session_id}/end",
    summary="상담 세션 이탈 종료",
    response_model=ApiResponseDTO[ChatSessionResponseDTO],
    responses={404: SESSION_NOT_FOUND, 409: NOT_ACTIVE, 429: RATE_LIMITED_RESPONSE},
    dependencies=[Depends(CHAT_SESSION_LIMIT)]
)
async def end_session(
    session_id: int,
    background_tasks: BackgroundTasks,
    current_user: UserClaimDTO = Depends(get_current_user),
    llm_service: LlmService = Depends(get_llm_service)
):
    session = await llm_service.end_session(current_user.id, session_id)

    # 사후요약은 응답을 보낸 뒤 만든다. (이미 요약된 세션이면 create_session_summary가 아무것도 하지 않는다)
    if session.status == ChatSessionStatus.ENDED:
        background_tasks.add_task(run_session_summary, session_id)

    return ApiResponseDTO(
        success=True,
        message="상담 세션 종료",
        data=session
    )


# 3. 대화 기록 조회 (커서 방식: afterSeq 이후 limit개, nextCursor가 null이면 마지막 페이지)
# TODO: limit 기본값 확정 필요 (임시값 20)
@router.get(
    "/sessions/{session_id}/messages",
    summary="상담 대화 기록 조회",
    response_model=ApiResponseDTO[MessageListResponseDTO],
    responses={404: SESSION_NOT_FOUND}
)
async def get_messages(
    session_id: int,
    after_seq: int | None = Query(default=None, alias="afterSeq", ge=0, description="이 seq 이후부터 조회 (없으면 처음부터)"),
    limit: int = Query(default=20, ge=1, le=100, description="한 번에 가져올 개수"),
    current_user: UserClaimDTO = Depends(get_current_user),
    llm_service: LlmService = Depends(get_llm_service)
):
    messages = await llm_service.get_messages(current_user.id, session_id, after_seq, limit)

    return ApiResponseDTO(
        success=True,
        message="대화 기록 조회 완료",
        data=messages
    )


# 4. 메시지 전송 (한 턴 처리: 사용자 메시지 저장 -> LLM 답변 -> 체크리스트 반영 -> 종료 판정)
# - 같은 clientMessageId로 재전송하면 이미 만든 답변을 돌려준다.
# - LLM이 재시도 후에도 실패하면 502 (detail: "llm답변 오류!"). 이 문구는 저장되지 않는다.
# TODO: 응답 코드 확정 필요 (임시 200)
@router.post(
    "/sessions/{session_id}/messages",
    summary="상담 메시지 전송",
    status_code=status.HTTP_200_OK,
    response_model=ApiResponseDTO[SendMessageResponseDTO],
    responses={403: AI_CONSENT_REQUIRED, 404: SESSION_NOT_FOUND, 409: NOT_ACTIVE, 429: RATE_LIMITED_RESPONSE, 502: LLM_FAILED},
    dependencies=[Depends(CHAT_CONSENTS), Depends(CHAT_MESSAGE_LIMIT)]
)
async def send_message(
    session_id: int,
    request: SendMessageRequestDTO,
    background_tasks: BackgroundTasks,
    current_user: UserClaimDTO = Depends(get_current_user),
    llm_service: LlmService = Depends(get_llm_service)
):
    result = await llm_service.send_message(
        current_user.id,
        session_id,
        request.client_message_id,
        request.content,
        request.input_type,
    )

    # 체크리스트 완료로 이번 턴에 종료됐으면 응답을 보낸 뒤 사후요약을 만든다.
    if result.session_status == ChatSessionStatus.ENDED:
        background_tasks.add_task(run_session_summary, session_id)

    return ApiResponseDTO(
        success=True,
        message="메시지 전송 완료",
        data=result
    )


# ============================================================
# 의사용 (prefix="/doctor")
# ============================================================

# 5. 예정 세션 생성 (한 번 호출에 세션 1건)
# - 담당 환자 확인, 기존 세션과 접속 기간 중복 확인, 체크리스트 항목 검증
@doctor_router.post(
    "/chat-sessions",
    summary="예정 상담 세션 생성",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponseDTO[ChatSessionResponseDTO],
    responses={400: INVALID_CHECKLIST, 403: NOT_IN_CHARGE, 409: PERIOD_OVERLAP}
)
async def create_scheduled_session(
    request: ScheduledSessionCreateDTO,
    current_doctor: UserClaimDTO = Depends(get_current_doctor),
    llm_service: LlmService = Depends(get_llm_service)
):
    session = await llm_service.create_scheduled_session(current_doctor.id, request)

    return ApiResponseDTO(
        success=True,
        message="예정 상담 세션 생성 완료",
        data=session
    )


# TODO: 의사에게 상담 데이터를 보내는 API (doctor_api.py, 담당자와 협의 필요)
# - 상담 세션은 이제 일일 스케줄러(llm_service.create_daily_sessions)가 만든다. 위 5번(의사 예정 세션 생성)은 프론트에서 부르지 않고 남겨 둔다.
# - 필요한 API 두 개 중 doctor_api.py에 이미 비슷한 것이 있다.
#   (1) 유저 id -> 이전 세션 목록: GET /doctor/patients/{patient_id}/chat-sessions
#       지금은 시작한 세션(started_at 있음)만 나온다. 미접속(MISSED) 세션도 보여 줄지 정해야 한다.
#   (2) 세션 id -> 메시지 + 세션 체크리스트 + 감정분석 + 위험분석: GET /doctor/chat-sessions/{session_id}
#       메시지·메시지별 감정분석·메시지별 위험 등급·사후요약은 있다.
#       세션 체크리스트는 GET /doctor/chat-sessions/{session_id}/checklist로 따로 내려준다. 아래 한 가지가 없다.
#       - 위험분석 행 전체 (risk_events: level, category, evidence, status 등). 지금은 메시지별 최고 등급만 내려간다.
#         llm_repository.find_session_risk_events(session_id)를 그대로 쓸 수 있다.
#   기존 응답 필드는 그대로 두고 ChatSessionDetailResponseDTO에 risk_events 필드를 추가하는 방식을 제안한다.
