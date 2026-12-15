from enum import Enum
from dataclasses import dataclass
from uuid import uuid4

class Zone(str, Enum):
    city = "city"
    district = "district"

class Status(str, Enum):
    searching = "searching"
    assigned = "assigned"
    arrived = "arrived"
    completed = "completed"
    cancelled = "cancelled"

ALLOWED = {
    Status.searching: {Status.assigned, Status.cancelled},
    Status.assigned: {Status.arrived, Status.cancelled},
    Status.arrived: {Status.completed, Status.cancelled},
    Status.completed: set(), Status.cancelled: set(),
}
DEMO_PLACES = {"home": Zone.city, "center": Zone.city, "district": Zone.district}

def quote(origin: str, destination: str) -> int:
    if origin == destination:
        raise ValueError("Выберите разные точки")
    if origin not in DEMO_PLACES or destination not in DEMO_PLACES:
        raise ValueError("Неизвестная демонстрационная точка")
    return 180 if Zone.district in (DEMO_PLACES[origin], DEMO_PLACES[destination]) else 140

@dataclass
class Ride:
    id: str
    origin: str
    destination: str
    price_rub: int
    status: Status = Status.searching

class DemoStore:
    def __init__(self):
        self.rides: dict[str, Ride] = {}

    def create(self, origin: str, destination: str) -> Ride:
        price = quote(origin, destination)
        ride = Ride(str(uuid4()), origin, destination, price)
        self.rides[ride.id] = ride
        return ride

    def transition(self, ride_id: str, target: Status) -> Ride:
        ride = self.rides[ride_id]
        if target not in ALLOWED[ride.status]:
            raise ValueError("Недопустимый переход статуса")
        ride.status = target
        return ride
