"""Presentation order for passenger tariffs, independent of polygon/price priority."""
import re
from .pricing import service_tariffs


def _district_rank(zone):
    if zone.get('category') == 'city':
        return 0
    name = re.sub(r'[\s/—–_-]+', '', zone['name'].casefold().replace('ё', 'е'))
    if name.startswith('сахар'):
        return 1
    if name in ('жд', 'железнодорожный', 'ждрайон'):
        return 2
    if name.startswith('промзон'):
        return 3
    return 4


def tariff_catalogue(config):
    zones = [z for z in config.get('zones', []) if z.get('category') != 'overlay']
    local = [z for z in zones if z.get('category') in ('city', 'district')]
    # Stable sorting keeps the administrator's order within each remaining group.
    local.sort(key=_district_rank)
    other = [z for z in zones if z.get('category') not in ('city', 'district')]

    def row(z):
        prices = z.get('prices')
        return {'name': z['name'], 'district': '', 'region': '',
                'price': prices['day'] if prices else z.get('price_rub'), 'prices': prices}

    # Keep the complete service block next to Klyuchi/Nakhalovka even if new
    # districts are appended later. Multiple polygons of the district stay together.
    def anchor(z):
        name=re.sub(r'[\s/—–_-]+','',z['name'].casefold().replace('ё','е'))
        return ('ключи' in name and 'нахалов' in name) or name in ('ключи','нахаловка')
    indexes=[i for i,z in enumerate(local) if anchor(z)]
    split=indexes[-1]+1 if indexes else len(local)
    return ([row(z) for z in local[:split]] + service_tariffs(config)
            + [row(z) for z in local[split:]] + [row(z) for z in other])
