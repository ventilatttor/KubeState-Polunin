"""Локальный HTTP API. Политики и команды проходят проверку до постановки в очередь."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Thread
from typing import Literal

from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from pydantic import Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .manager import Manager, Conflict, message
from .history import encode
from .policies import Scaling, Migration, Input
from .simulation import Simulation
from .settings import stand, NAMES


Pod = Literal[*NAMES]
Worker = Literal[*stand.workers]


class Move(Input):
    pod: Pod
    target: Worker


class Write(Input):
    pod: Pod
    value: str = Field(min_length=1, max_length=256)


class Load(Input):
    target: Worker | Literal["app"] | None


class Scale(Input):
    replicas: int = Field(ge=1, le=4)


def create(manager):
    @asynccontextmanager
    async def lifespan(app):
        thread = Thread(target=manager.loop, daemon=True)
        thread.start()
        yield
        manager.stop.set()
        thread.join(timeout=5)

    app = FastAPI(title="KubeState Manager", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver", "[::1]"],
    )

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Запрещаем внешним страницам отправлять команды через браузер оператора.
        if request.method in ("POST", "PUT") and (
            request.headers.get("content-type", "").split(";")[0] != "application/json"
            or request.headers.get("origin", str(request.base_url).rstrip("/"))
            != str(request.base_url).rstrip("/")
        ):
            return JSONResponse({"detail": "Требуется локальный JSON-запрос"}, 403)
        return await call_next(request)

    @app.exception_handler(Conflict)
    async def busy(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        for err in exc.errors():
            error = err.get("ctx", {}).get("error")
            if isinstance(error, ValueError):
                return JSONResponse({"detail": str(error)}, 422)
        return JSONResponse(
            {"detail": "Некорректные параметры. Проверьте поля и границы значений"}, 422
        )

    @app.get("/api/health")
    def health():
        s = manager.cluster()
        return {key: s[key] for key in ("api", "metrics", "mode", "time", "error")}

    @app.get("/api/cluster")
    def cluster():
        return manager.cluster()

    @app.get("/api/metrics")
    def metrics(minutes: int = Query(60, ge=1, le=1440)):
        return manager.store.query(minutes, metrics=True)

    @app.get("/api/events")
    @app.get("/api/events/export")
    def events(
        request: Request,
        minutes: int = Query(1440, ge=1, le=43200),
        kind: str = "",
        status: str = "",
    ):
        rows = manager.store.query(minutes, kind, status)
        if request.url.path.endswith("export"):
            # В выгрузке оставляем хеши, исключая текст контрольных записей.
            for row in rows:
                for key in ("before", "after"):
                    row[key].pop("value", None)
            return Response(
                encode(rows),
                media_type="application/json",
                headers={"Content-Disposition": "attachment; filename=kubestate.json"},
            )
        return rows

    @app.get("/api/operations/{id}")
    def operation(id: str):
        items = manager.store.query(id=id)
        if not items:
            raise HTTPException(404, "Операция не найдена")
        return items[0]

    @app.put("/api/scaling")
    def scaling(policy: Scaling):
        return manager.submit("policy", dict(name="scaling", value=policy))

    @app.put("/api/migration")
    def migration(policy: Migration):
        return manager.submit("policy", dict(name="migration", value=policy))

    @app.post("/api/scale")
    def scale(body: Scale):
        return manager.submit("scale", body.model_dump())

    @app.post("/api/migrations")
    def migrate(body: Move):
        return manager.submit("migrate", body.model_dump())

    @app.post("/api/load")
    def load(body: Load):
        return manager.submit("load", body.model_dump())

    @app.post("/api/reset")
    def reset(body: Input):
        return manager.submit("reset", {})

    @app.post("/api/demo/data")
    def write(body: Write):
        return manager.submit("write", body.model_dump())

    @app.get("/api/demo/data")
    def read(pod: Pod):
        try:
            return manager.adapter.data(pod)
        except Exception as exc:
            raise HTTPException(503, message(exc)) from exc

    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app


def factory():
    mode = os.getenv("MODE", "REAL")
    if mode == "REAL":
        from .real import Real

        adapter = Real()
    elif mode == "SIMULATION":
        adapter = Simulation()
    else:
        raise ValueError("MODE должен быть REAL или SIMULATION")
    interval = int(os.getenv("INTERVAL", stand.interval))
    if not 4 <= interval <= 300:
        raise ValueError("INTERVAL вне диапазона 4..300")
    return create(Manager(adapter, os.getenv("DB", "state.db"), mode, interval))
