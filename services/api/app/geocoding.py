"""Local OSM address index. No guesses at house numbers or external geocoder keys."""
import json, math
from pathlib import Path
from functools import lru_cache

@lru_cache(maxsize=1)
def addresses():
    try: return json.loads(Path(__file__).with_name('address_index.json').read_text())['addresses']
    except (OSError, ValueError, KeyError): return []

def resolve_address(lat, lon, radius=300):
    best, distance = None, radius
    for item in addresses():
        dy=math.radians(item['lat']-lat);dx=math.radians(item['lon']-lon)
        h=math.sin(dy/2)**2+math.cos(math.radians(lat))*math.cos(math.radians(item['lat']))*math.sin(dx/2)**2
        meters=6371000*2*math.asin(math.sqrt(min(1,h)))
        if meters < distance: best,distance=item,meters
    return {'latitude':lat,'longitude':lon,'label':best['label'] if best else f'Точка на карте · {lat:.5f}, {lon:.5f}', 'address_found':best is not None}

def canonical_label(point):
    if point.label.lower().startswith(('моё местоположение','мое местоположение','точка на карте','моя геопозиция')):
        point.label=resolve_address(point.latitude,point.longitude)['label']
