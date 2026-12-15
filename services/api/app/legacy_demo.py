from dataclasses import asdict
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict
from .domain import DemoStore, Status, quote

app = FastAPI(title="ЕДУ Demo API", version="0.1.0", description="Локальный демосервер, без авторизации и реальных заказов")
store = DemoStore()

class Route(BaseModel):
    model_config = ConfigDict(extra="forbid")
    origin: str
    destination: str

class Transition(BaseModel):
    status: Status

@app.get("/health")
def health():
    return {"status": "ok", "mode": "demo", "storage": "memory"}

@app.post("/v1/quotes")
def get_quote(route: Route):
    try:
        return {"price_rub": quote(route.origin, route.destination), "currency": "RUB", "mode": "demo", "policy_version": "demo-1"}
    except ValueError as error:
        raise HTTPException(422, str(error)) from error

@app.post("/v1/rides", status_code=201)
def create_ride(route: Route):
    try:
        return asdict(store.create(route.origin, route.destination))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error

@app.get("/v1/rides/{ride_id}")
def get_ride(ride_id: str):
    if ride_id not in store.rides:
        raise HTTPException(404, "Заказ не найден")
    return asdict(store.rides[ride_id])

@app.post("/v1/rides/{ride_id}/demo-transition")
def transition(ride_id: str, request: Transition):
    try:
        return asdict(store.transition(ride_id, request.status))
    except KeyError as error:
        raise HTTPException(404, "Заказ не найден") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
