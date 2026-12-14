from fastapi import FastAPI

app = FastAPI(title="Provena API")


@app.get("/health")
async def health():
    return {"status": "ok"}