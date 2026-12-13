import os
import asyncio
import logging
from dotenv import load_dotenv
from fastapi import FastAPI, Depends
from app.security.cors import setup_cors
from app.security.security_headers import set_up_security
from app.security.settings_check import check_production_settings
from app.security.app_env import IS_PRODUCTION
from contextlib import asynccontextmanager
from app.infrastructure.postgresql import engine, Base, AsyncSessionLocal
from app.infrastructure.redis import start_redis_client
from app.infrastructure.s3 import start_s3_client
from app.infrastructure.kakao_map import start_kakao_map_client
from app.ml.emotion_analysis import EmotionAnalyzer
from app.ml.risk_analysis import F6_LEXICON, RiskAnalyzer
import app.models
from app.api import doctor_schedule_api
from app.api import auth_api, user_api, memo_api, doctor_verification_api, doctor_api, mypage_api, mood_record_api, reflection_api, diary_api, calendar_api, care_task_api, point_api, llm_api, care_request_api, sleep_record_api, myroom_api, consent_api, admin_api, hospital_owner_api, kakao_map_api
from app.api import notification_api
from app.dependencie.consent_dependency import require_signup_consents
from app.dependencie.patient_dependency import require_app_patient
from app.service.schedule_reminder_service import run_schedule_reminder_loop
from app.service.care_request_service import run_care_request_expire_loop
from app.service.llm_service import run_daily_session_loop
from app.service.risk_batch_service import run_risk_batch_loop
from app.service.notification_service import run_notification_push_loop
from app.seed.base_data import run_startup_seed

load_dotenv()

# 앱 로그 설정 (한 곳): app.* 모듈과 main의 logging.getLogger(__name__) 로그를 콘솔로 출력한다.
# - 레벨은 LOG_LEVEL(기본 INFO). uvicorn 로거와 루트 로거는 건드리지 않는다. (propagate=False로 중복 출력 방지)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
for _name in ("app", __name__):
    _logger = logging.getLogger(_name)
    if not _logger.handlers:
        _handler = logging.StreamHandler()
        _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        _logger.addHandler(_handler)
    _logger.setLevel(LOG_LEVEL)
    _logger.propagate = False

logger = logging.getLogger(__name__)

# 운영(APP_ENV=production)에서 개발용 설정이 남아 있으면 여기서 서버 시작을 멈춘다. (개발 환경은 검사 안 함)
# - 로그 설정 뒤에 불러야 CORS 경고가 위 형식으로 찍힌다.
check_production_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 비동기 연결
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        logger.info("PostgreSQL 연결 성공")

    # 기준 데이터(미션·체크리스트·아이템·표정·꽃) 중 없는 id만 넣는다. (AUTO_SEED_BASE_DATA=false면 건너뜀)
    await run_startup_seed()

    async with start_redis_client(app):
        logger.info("Redis 연결 성공")

        async with start_s3_client(app):
            logger.info("S3 연결 성공")

            async with start_kakao_map_client(app):
                logger.info("카카오맵 클라이언트 준비 완료")

                # 4. 감정분석 모델 로드 (서버가 요청을 받기 전에. 실패하면 감정분석 없이 진행)
                try:
                    app.state.emotion_analyzer = await asyncio.to_thread(EmotionAnalyzer)
                    logger.info("감정분석 모델 로드 성공 (%s)", app.state.emotion_analyzer.model_version)
                except Exception:
                    app.state.emotion_analyzer = None
                    logger.exception("감정분석 모델 로드 실패 (감정분석 없이 진행)")

                # 4-1. 위험분석(F6) 로드 (감정분석과 같은 방식)
                # - 모델만 없으면 규칙만으로 판정하고, 위험 사전까지 실패하면 None (위험분석 없이 진행)
                try:
                    app.state.risk_analyzer = await asyncio.to_thread(RiskAnalyzer)
                    logger.info("위험분석 로드 성공 (%s)", app.state.risk_analyzer.mode)
                # - 위험 사전은 커밋하지 않는 파일(AI Hub 파생물)이라 서버마다 따로 넣는다. 없거나 다르면 조용히 꺼지지 않게 error로 남긴다.
                except FileNotFoundError:
                    app.state.risk_analyzer = None
                    logger.error("F6 위험분석 꺼짐: 위험 사전 없음(F6_LEXICON=%s)", F6_LEXICON)
                except Exception:
                    app.state.risk_analyzer = None
                    logger.exception("F6 위험분석 꺼짐: 위험 사전 해시가 다르거나 읽기 실패(F6_LEXICON=%s)", F6_LEXICON)

                # 5. 백그라운드 스케줄러 시작 (일정 알림, 진료 요청 무응답 처리, 일일 상담 세션 생성/정리, 앱 푸시 발송. 서버 종료 시 취소)
                # - lifespan의 yield는 이 한 곳뿐이다. yield 앞은 시작 처리, finally는 종료 처리
                background_tasks = [
                    asyncio.create_task(run_schedule_reminder_loop(AsyncSessionLocal)),
                    asyncio.create_task(run_care_request_expire_loop(AsyncSessionLocal)),
                    asyncio.create_task(run_daily_session_loop(AsyncSessionLocal)),
                    asyncio.create_task(run_risk_batch_loop(AsyncSessionLocal)),
                    asyncio.create_task(run_notification_push_loop(AsyncSessionLocal)),
                ]
                try:
                    yield
                finally:
                    # 종료 시 스케줄러 task를 모두 멈춘다
                    for task in background_tasks:
                        task.cancel()
                    await asyncio.gather(*background_tasks, return_exceptions=True)

# 운영(APP_ENV=production)에서는 API 문서(/docs, /redoc, /openapi.json)를 끈다. 개발은 그대로 둔다.
app = FastAPI(
    lifespan=lifespan,
    title="Fast API Service",
    description="파이썬 백엔드 구축!😎",
    version="1.0.0",
    docs_url=None if IS_PRODUCTION else "/docs", # Swagger
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json"
)

setup_cors(app) 
set_up_security(app)

@app.get("/")
def health_check():
    return {"message": "Hello World"}






# 가입 필수 동의(약관·개인정보·건강정보 등)를 마치지 않은 회원은 회원 기능 API를 쓸 수 없다. (403 CONSENT_REQUIRED)
# - 적용하지 않음: auth, users(내 정보 조회·수정·탈퇴는 동의 전에도 가능), consents,
#   admin, doctor_verification_api.router(의사 승인 신청은 엔드포인트에서 따로 검사)
APP_PATIENT_ONLY = [Depends(require_app_patient)]
SIGNUP_CONSENTS = [Depends(require_signup_consents)]

app.include_router(auth_api.router, prefix="/auth", tags=["auth"])
app.include_router(user_api.router, prefix="/users", tags=["users"])
app.include_router(consent_api.router, prefix="/consents", tags=["consents"])
app.include_router(doctor_api.router, prefix="/doctor", tags=["doctor"], dependencies=SIGNUP_CONSENTS)
app.include_router(doctor_schedule_api.router, prefix="/doctor", tags=["doctor-schedule"], dependencies=SIGNUP_CONSENTS)
app.include_router(calendar_api.router, prefix="/calendar", tags=["calendar"],dependencies=APP_PATIENT_ONLY)
app.include_router(memo_api.router, prefix="/doctor", tags=["memo"], dependencies=SIGNUP_CONSENTS)
app.include_router(mypage_api.router, prefix="/mypage", tags=["mypage"], dependencies=APP_PATIENT_ONLY)
app.include_router(mood_record_api.router, prefix="/mood-records", tags=["mood-records"], dependencies=APP_PATIENT_ONLY)
app.include_router(reflection_api.router, prefix="/reflections", tags=["reflections"], dependencies=APP_PATIENT_ONLY)
app.include_router(diary_api.router, prefix="/diaries", tags=["diaries"], dependencies=APP_PATIENT_ONLY)
app.include_router(sleep_record_api.router, prefix="/sleep-records", tags=["sleep-records"], dependencies=APP_PATIENT_ONLY)
app.include_router(care_task_api.router, prefix="/care-tasks", tags=["care-tasks"], dependencies=APP_PATIENT_ONLY)
app.include_router(doctor_verification_api.router, prefix="/doctor", tags=["doctor-verification"])
app.include_router(doctor_verification_api.admin_router, prefix="/admin", tags=["admin"])
app.include_router(admin_api.router, prefix="/admin", tags=["admin"])
app.include_router(hospital_owner_api.router, prefix="/doctor", tags=["doctor-hospital-owner"], dependencies=SIGNUP_CONSENTS)
app.include_router(llm_api.router, prefix="/chat", tags=["chat"], dependencies=APP_PATIENT_ONLY)
app.include_router(llm_api.doctor_router, prefix="/doctor", tags=["doctor-chat"], dependencies=SIGNUP_CONSENTS)
app.include_router(point_api.router, prefix="/points", tags=["points"], dependencies=APP_PATIENT_ONLY)
app.include_router(care_request_api.router, prefix="/care-requests", tags=["care-requests"], dependencies=SIGNUP_CONSENTS)
app.include_router(care_request_api.doctor_router, prefix="/doctor", tags=["doctor-care-requests"], dependencies=SIGNUP_CONSENTS)
app.include_router(kakao_map_api.router, prefix="/maps", tags=["maps"], dependencies=APP_PATIENT_ONLY)
app.include_router(myroom_api.router, prefix="/myroom", tags=["myroom"], dependencies=APP_PATIENT_ONLY)
app.include_router(notification_api.router, prefix="/notifications", tags=["notification"], dependencies=SIGNUP_CONSENTS)
