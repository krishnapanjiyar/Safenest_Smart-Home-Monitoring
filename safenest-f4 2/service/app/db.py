import os
import asyncpg
import redis.asyncio as redis
from pymongo import MongoClient

PG_DSN = os.environ["PG_DSN"]
_pool: asyncpg.Pool | None = None

async def pg_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(PG_DSN, min_size=2, max_size=20)
    return _pool

mongo = MongoClient(os.environ["MONGO_URI"])
mdb = mongo["safenest"]
r = redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
