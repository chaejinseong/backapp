import os
import httpx
from dotenv import load_dotenv

load_dotenv()

# Expo 푸시 알림 서비스 (앱이 expo-notifications로 받은 ExponentPushToken[...]으로 보낸다)
# - https://docs.expo.dev/push-notifications/sending-notifications/
# - EXPO_ACCESS_TOKEN: Expo 계정에서 "Enhanced Security for Push Notifications"를 켰을 때만 필요하다.
EXPO_PUSH_URL = os.getenv("EXPO_PUSH_URL", "https://exp.host/--/api/v2/push/send")
EXPO_ACCESS_TOKEN = os.getenv("EXPO_ACCESS_TOKEN")

# 한 번에 보낼 수 있는 메시지 수 (Expo 제한)
EXPO_PUSH_CHUNK_SIZE = 100
EXPO_TIMEOUT_SECONDS = 10.0


# 푸시 발송용 httpx 클라이언트 (스케줄러 루프에서 하나를 만들어 재사용한다)
def create_expo_push_client() -> httpx.AsyncClient:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if EXPO_ACCESS_TOKEN:
        headers["Authorization"] = f"Bearer {EXPO_ACCESS_TOKEN}"
    return httpx.AsyncClient(headers=headers, timeout=EXPO_TIMEOUT_SECONDS)


# 메시지 보내기 -> 더 쓸 수 없는 토큰 목록 (DeviceNotRegistered)
# - messages: [{"to": 토큰, "title": ..., "body": ..., "data": {...}}]
# - 응답 data[i]는 messages[i]의 결과(ticket)다.
async def send_expo_push(client: httpx.AsyncClient, messages: list[dict]) -> list[str]:
    dead_tokens: list[str] = []
    for start in range(0, len(messages), EXPO_PUSH_CHUNK_SIZE):
        chunk = messages[start:start + EXPO_PUSH_CHUNK_SIZE]
        response = await client.post(EXPO_PUSH_URL, json=chunk)
        response.raise_for_status()
        for message, ticket in zip(chunk, response.json()["data"]):
            if ticket.get("details", {}).get("error") == "DeviceNotRegistered":
                dead_tokens.append(message["to"])
    return dead_tokens
