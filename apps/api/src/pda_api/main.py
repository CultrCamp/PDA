from typing import Literal, TypedDict

from fastapi import FastAPI, Response

app = FastAPI(title="AI Companion API", openapi_url=None)


class Liveness(TypedDict):
    status: Literal["ok"]


@app.get("/health/live")
async def liveness(response: Response) -> Liveness:
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok"}
