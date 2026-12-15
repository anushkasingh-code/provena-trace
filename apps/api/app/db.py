import asyncio

import psycopg

from app.config import settings


async def check_connection() -> int:
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        cur = await conn.execute("select 1")
        row = await cur.fetchone()
        return row[0]


if __name__ == "__main__":
    print(asyncio.run(check_connection(), loop_factory=asyncio.SelectorEventLoop))