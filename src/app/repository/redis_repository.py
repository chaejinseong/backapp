from collections.abc import AsyncIterator
from app.infrastructure.redis import get_redis_db
from redis.asyncio import Redis
from fastapi import Depends

class RedisRepository:

    # 생성자 주입
    def __init__(self, redis_client: Redis):
        self.redis_client = redis_client

    async def set(self, key: str, value: str, ex: int = 3600) -> None:
        await self.redis_client.set(key, value, ex)

    async def get(self, key: str) -> str | None:
        return await self.redis_client.get(key)

    async def exists(self, key: str) -> bool:
        result = await self.redis_client.exists(key)
        return result > 0

    async def delete(self, key: str) -> None:
        await self.redis_client.delete(key)

    async def delete_many(self, *keys: str) -> None:
        if keys:
            await self.redis_client.delete(*keys)

    # 해시 (로그인 세션 저장용)
    async def hset(self, key: str, mapping: dict, ex: int) -> None:
        async with self.redis_client.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping=mapping)
            pipe.expire(key, ex)
            await pipe.execute()

    async def hgetall(self, key: str) -> dict:
        return await self.redis_client.hgetall(key)

    # 정렬 집합 (회원별 세션 id 목록, score = 만든 시각)
    async def zadd(self, key: str, member: str, score: float, ex: int) -> None:
        async with self.redis_client.pipeline(transaction=True) as pipe:
            pipe.zadd(key, {member: score})
            pipe.expire(key, ex)
            await pipe.execute()

    async def zrange(self, key: str) -> list[str]:
        return await self.redis_client.zrange(key, 0, -1)  # score 오름차순 (오래된 것부터)

    async def zrem(self, key: str, *members: str) -> None:
        if members:
            await self.redis_client.zrem(key, *members)

    # Lua 스크립트 실행 (여러 키를 한 번에 비교·변경해야 할 때)
    # - Redis 서버의 EVAL이다. 코드에 고정된 스크립트만 넘기고 사용자 입력은 args로만 넘긴다.
    async def eval(self, script: str, keys: list[str], args: list) -> int:
        return await self.redis_client.eval(script, len(keys), *keys, *args)

    # 1회용 키: 값을 꺼내면서 바로 삭제 (MULTI 트랜잭션이라 동시에 두 번 꺼내도 한 번만 값이 나온다)
    async def pop(self, key: str) -> str | None:
        async with self.redis_client.pipeline(transaction=True) as pipe:
            pipe.get(key)
            pipe.delete(key)
            value, _ = await pipe.execute()
        return value

    # Pub/Sub 보내기 (구독 중인 모든 서버 워커에 전달)
    async def publish(self, channel: str, message: str) -> None:
        await self.redis_client.publish(channel, message)

    # Pub/Sub 받기: 채널에 온 메시지를 하나씩 돌려준다. (구독 연결은 반복이 끝나면 닫힌다)
    async def listen(self, channel: str) -> AsyncIterator[str]:
        async with self.redis_client.pubsub() as pubsub:
            await pubsub.subscribe(channel)
            async for message in pubsub.listen():
                if message["type"] == "message":
                    yield message["data"]


# 주입 팩토리 메서드
def get_redis_repository(redis_client: Redis = Depends(get_redis_db)):
    return RedisRepository(redis_client)