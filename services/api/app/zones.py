"""Future coordinate pricing core. No real zones are configured or published."""
from dataclasses import dataclass
from math import isfinite

Point = tuple[float, float]  # longitude, latitude

def valid_point(point: Point) -> bool:
    return len(point) == 2 and all(isfinite(v) for v in point) and -180 <= point[0] <= 180 and -90 <= point[1] <= 90

def rectangle(west: float, south: float, east: float, north: float) -> tuple[Point, ...]:
    if not (valid_point((west, south)) and valid_point((east, north)) and west < east and south < north):
        raise ValueError('Invalid bounds')
    return ((west,south), (east,south), (east,north), (west,north), (west,south))

@dataclass(frozen=True)
class PriceZone:
    id: str
    ring: tuple[Point, ...]
    price_rub: int
    priority: int = 0

    def __post_init__(self):
        if self.price_rub <= 0 or len(self.ring) < 4 or self.ring[0] != self.ring[-1] or not all(valid_point(p) for p in self.ring):
            raise ValueError('Invalid zone')
        # Publication additionally requires PostGIS ST_IsValid (reject self intersections).

    def covers(self, point: Point) -> bool:
        if not valid_point(point): raise ValueError('Invalid coordinate')
        x, y = point
        inside = False
        for (ax, ay), (bx, by) in zip(self.ring, self.ring[1:]):
            cross = (x-ax)*(by-ay) - (y-ay)*(bx-ax)
            if abs(cross) < 1e-12 and min(ax,bx) <= x <= max(ax,bx) and min(ay,by) <= y <= max(ay,by):
                return True
            if (ay > y) != (by > y) and x < (bx-ax)*(y-ay)/(by-ay)+ax:
                inside = not inside
        return inside

class ZonePricing:
    def __init__(self, zones: list[PriceZone], route_prices: dict[tuple[str,str],int] | None = None):
        self.zones = zones
        self.route_prices = route_prices or {}

    def zone_at(self, point: Point) -> PriceZone:
        if not valid_point(point): raise ValueError('Invalid coordinate')
        candidates = sorted((z for z in self.zones if z.covers(point)), key=lambda z: z.priority, reverse=True)
        if not candidates: raise ValueError('Outside configured zones')
        if len(candidates) > 1 and candidates[0].priority == candidates[1].priority:
            raise ValueError('Ambiguous overlapping zones; set priority')
        return candidates[0]

    def quote(self, origin: Point, destination: Point) -> dict:
        a, b = self.zone_at(origin), self.zone_at(destination)
        if a.id == b.id:
            price = a.price_rub
        else:
            price = self.route_prices.get((a.id, b.id))
            if price is None: raise ValueError('Inter-zone route price not configured')
        if price <= 0: raise ValueError('Invalid route price')
        return {'price_rub':price, 'origin_zone':a.id, 'destination_zone':b.id}
