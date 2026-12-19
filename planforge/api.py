from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import db, service


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="planforge", version="0.1.0", lifespan=lifespan)


class ResourceIn(BaseModel):
    key: str
    name: str | None = None
    capacity: int = Field(default=1, gt=0)


class TaskIn(BaseModel):
    key: str
    name: str | None = None
    duration: int = Field(gt=0)
    resource_key: str
    demand: int = Field(default=1, gt=0)
    release: int = Field(default=0, ge=0)
    deadline: int | None = None
    predecessors: list[str] = []


class DowntimeIn(BaseModel):
    resource_key: str
    start: int = Field(ge=0)
    end: int
    reason: str = ""


class PlanIn(BaseModel):
    name: str
    horizon_minutes: int = Field(gt=0)
    resources: list[ResourceIn]
    tasks: list[TaskIn]
    downtime: list[DowntimeIn] = []


class EntryIn(BaseModel):
    task_key: str
    start: int
    end: int


class ValidateIn(BaseModel):
    entries: list[EntryIn]


class ReplanIn(BaseModel):
    disruptions: list[dict] = []
    completed_task_keys: list[str] = []


def _call(fn, *args):
    try:
        return fn(*args)
    except service.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except service.PlanError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/plans", status_code=201)
def create_plan(plan: PlanIn) -> dict:
    plan_id = _call(service.create_plan, plan.model_dump())
    return {"id": plan_id}


@app.get("/plans/{plan_id}")
def get_plan(plan_id: int) -> dict:
    return _call(service.get_plan, plan_id)


@app.post("/plans/{plan_id}/solve")
def solve_plan(plan_id: int) -> dict:
    return _call(service.solve_plan, plan_id)


@app.post("/plans/{plan_id}/replan")
def replan(plan_id: int, body: ReplanIn) -> dict:
    return _call(service.replan, plan_id, body.model_dump())


@app.get("/plans/{plan_id}/schedule")
def latest_schedule(plan_id: int) -> dict:
    return _call(service.latest_schedule, plan_id)


@app.post("/plans/{plan_id}/validate")
def validate(plan_id: int, body: ValidateIn) -> dict:
    return _call(
        service.validate_entries,
        plan_id,
        [e.model_dump() for e in body.entries],
    )
