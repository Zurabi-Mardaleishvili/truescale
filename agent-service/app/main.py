import os
import psycopg
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

def parse_origins(raw: str) -> list[str]:
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=parse_origins(os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000")),
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/health/db")
def health_db(x_access_code: str = Header(default="")):
    if x_access_code != os.environ.get("DEMO_ACCESS_CODE"):
        raise HTTPException(status_code=403)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        return {"db": conn.execute("select 1").fetchone()[0] == 1}
