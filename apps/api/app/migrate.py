import asyncio
import pathlib

import psycopg

from app.config import settings

MIGRATIONS_DIR = pathlib.Path(__file__).resolve().parent.parent / "migrations"


async def migrate() -> None:
    async with await psycopg.AsyncConnection.connect(
        settings.database_url, autocommit=True
    ) as conn:
        await conn.execute(
            "create table if not exists schema_migrations ("
            "version text primary key, "
            "applied_at timestamptz not null default now())"
        )
        cur = await conn.execute("select version from schema_migrations")
        applied = {row[0] for row in await cur.fetchall()}

        pending = [
            p for p in sorted(MIGRATIONS_DIR.glob("*.sql")) if p.name not in applied
        ]
        if not pending:
            print("nothing to apply")
            return

        for path in pending:
            async with conn.transaction():
                await conn.execute(path.read_text())
                await conn.execute(
                    "insert into schema_migrations (version) values (%s)", (path.name,)
                )
            print("applied", path.name)


if __name__ == "__main__":
    asyncio.run(migrate(), loop_factory=asyncio.SelectorEventLoop)
