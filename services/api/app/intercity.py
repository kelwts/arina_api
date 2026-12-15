"""City catalogue assembled from built-in cities and published administrator data."""
import json
from pathlib import Path
from shapely.geometry import Polygon


def catalogue(config):
    cities=json.loads(Path(__file__).with_name('intercity_seed.json').read_text())['rows']
    cities.extend(config.get('intercity_cities', []))
    for city in cities:
        city.setdefault('region', 'Межгород')
        city['points']=[]
        for z in config.get('zones', []):
            centre=z['id']=='intercity-'+city['id']
            if not centre and z.get('intercity_city_id')!=city['id']:continue
            if z.get('category') not in ('village','distance'):continue
            shape=Polygon(z['ring']);point=shape.centroid
            if not shape.covers(point):point=shape.representative_point()
            prices=z.get('prices')
            city['points'].append({'id':z['id'],'name':z.get('intercity_point_name') or 'Центр',
                'label':z['name'] if not centre else city['name']+' · центр',
                'latitude':point.y,'longitude':point.x,'price':prices['day'] if prices else None})
    return cities
