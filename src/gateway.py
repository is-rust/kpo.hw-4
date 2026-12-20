import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.openapi.utils import get_openapi

from src import orders, payments

UPSTREAMS = {
    "accounts": os.getenv("PAYMENTS_URL", "http://127.0.0.1:8001").rstrip("/"),
    "orders": os.getenv("ORDERS_URL", "http://127.0.0.1:8002").rstrip("/"),
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        app.state.client = client
        yield


app = FastAPI(
    title="ВышМаркет",
    description="Укажите X-User-Id в каждом запросе. Суммы указаны в копейках.",
    lifespan=lifespan,
    redoc_url=None,
)


def openapi() -> dict:
    if app.openapi_schema is None:
        app.openapi_schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=[*payments.app.routes, *orders.app.routes],
        )
    return app.openapi_schema


app.openapi = openapi


@app.api_route("/{resource}", methods=["GET", "POST"], include_in_schema=False)
@app.api_route("/{resource}/{path:path}", methods=["GET", "POST"], include_in_schema=False)
async def forward(request: Request, resource: str):
    upstream = UPSTREAMS.get(resource)
    if upstream is None:
        raise HTTPException(404, "Маршрут не найден")

    try:
        response = await request.app.state.client.request(
            request.method,
            f"{upstream}{request.url.path}",
            params=request.query_params.multi_items(),
            headers={
                name: request.headers[name]
                for name in ("X-User-Id", "Content-Type")
                if name in request.headers
            },
            content=await request.body(),
        )
    except httpx.RequestError as error:
        raise HTTPException(502, "Сервис недоступен") from error

    return Response(
        content=response.content,
        status_code=response.status_code,
        headers={
            name: response.headers[name]
            for name in ("Content-Type", "Allow", "Location")
            if name in response.headers
        },
    )
