from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, HTTPException

from app.db import pool
from app.schemas import JobCreate, JobOut

JOB_COLUMNS = "id, claim_text, status, verdict, verdict_rule, created_at"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await pool.open()
    yield
    await pool.close()


app = FastAPI(title="Provena API", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/jobs", response_model=JobOut, status_code=201)
async def create_job(body: JobCreate):
    async with pool.connection() as conn:
        cur = await conn.execute(
            f"insert into jobs (claim_text) values (%s) returning {JOB_COLUMNS}",
            (body.claim_text.strip(),),
        )
        return await cur.fetchone()


@app.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: UUID):
    async with pool.connection() as conn:
        cur = await conn.execute(
            f"select {JOB_COLUMNS} from jobs where id = %s", (job_id,)
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="job not found")
    return row