from fastapi import Request, HTTPException, status, Depends
from starlette.requests import HTTPConnection

from app.schema.user_schema import UserClaimDTO
from app.enums.user_enum import UserRole
from app.schema.auth_schema import JwtTokenDTO
from app.util.jwt_token_util import parse_token
from app.service.auth_service import AuthService, get_auth_service
from app.repository.user_repository import UserRepository, get_user_repository

BEARER_PREFIX = "Bearer "


# 0. request -> access_token (없으면 None)
# - 웹: access_token 쿠키 (먼저 본다 -> 웹 동작은 그대로)
# - 모바일 앱: 쿠키를 쓸 수 없으므로 Authorization: Bearer {access_token} 헤더
# - HTTPConnection: HTTP 요청과 WebSocket 연결(예약 채팅 /care-requests/{id}/ws)에서 함께 쓴다.
def get_access_token_from_request(request: HTTPConnection) -> str | None:
    access_token = request.cookies.get("access_token")
    if access_token:
        return access_token

    authorization = request.headers.get("Authorization") or ""
    if authorization.startswith(BEARER_PREFIX):
        return authorization[len(BEARER_PREFIX):].strip() or None

    return None


# 매 번 로그인이 필요한 페이지들은 토큰 가져와야한다.
# 토큰을 디코드해서 payload가 필요하다.
# 한 번에 처리하자!
# 1. request -> access_token -> 블랙리스트 확인 -> decode -> user_claims
# - refresh 토큰이나 이 배포 전 형식(typ 없음) 토큰은 parse_token이 거부한다 -> 401 (배포 직후 기존 사용자는 즉시 다시 로그인)
async def get_current_user(
    request: HTTPConnection,
    auth_service: AuthService = Depends(get_auth_service)
) -> UserClaimDTO:
    access_token = get_access_token_from_request(request)

    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="get_current_user 로그인 세션이 만료되었습니다."
        )

    # 로그아웃된 토큰은 사용 불가
    if await auth_service.is_blacklisted_token(access_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="get_current_user 로그아웃된 토큰입니다."
        )

    try:
        claims = parse_token(access_token)
        return claims

    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="get_current_user parse_token 유효하지 않은 토큰입니다."
        )


# 2. 의사 전용 API: get_current_user + role == doctor 확인 + 정지 확인 -> 아니면 403
# - role은 JWT에 담겨 있어 DB 조회 없이 확인한다.
# - 관리자가 의사 승인(POST /admin/doctor-verifications/{id}/approve)하면 users.role=doctor가 된다.
#   토큰 재발급(/auth/refresh)은 DB의 현재 role로 토큰을 만들므로, 승인 후 재발급하면 doctor로 바뀐다.
# - 정지: 의사 본인 또는 소속 병원에 진행 중 정지가 있으면 403. 정지가 풀리면 바로 다시 쓸 수 있다. (매 요청 EXISTS 1번)
#   프론트는 detail이 DOCTOR_SUSPENDED로 시작하면 정지 안내를 보여 준다.
async def get_current_doctor(
    current_user: UserClaimDTO = Depends(get_current_user),
    user_repo: UserRepository = Depends(get_user_repository)
) -> UserClaimDTO:
    if current_user.role != UserRole.DOCTOR:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="get_current_doctor 의사만 사용할 수 있습니다."
        )

    if await user_repo.is_doctor_suspended(current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="DOCTOR_SUSPENDED 계정이 정지되었습니다."
        )

    return current_user


# 3. request -> access_token, refresh_token(JwtTokenDTO)
# - 모바일(Bearer)은 refresh_token 쿠키가 없어 None이다.
#   로그아웃은 access_token의 세션 id로 그 세션을 지우므로 None이어도 충분하다.
def get_tokens(request: Request) -> JwtTokenDTO:
    access_token = get_access_token_from_request(request)
    refresh_token = request.cookies.get("refresh_token")

    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="get_tokens 로그인 세션이 만료되었습니다."
        )

    return JwtTokenDTO(
        access_token=access_token,
        refresh_token=refresh_token
    )