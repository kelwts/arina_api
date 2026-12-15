"""Fetch OSRM data from at most two explicitly configured routing endpoints."""
import json
import logging
import os
import urllib.request
from functools import lru_cache
from http.client import HTTPException
from urllib.parse import urlsplit


logger = logging.getLogger(__name__)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# A redirect or ambient HTTP proxy must not introduce another routing endpoint.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _endpoint(name, value, allowed_hosts):
    value = value.strip().rstrip('/')
    if not value:
        return ''
    try:
        url = urlsplit(value)
        valid = (
            url.scheme in ('http', 'https')
            and url.hostname
            and url.username is None
            and url.password is None
            and url.port != 0
            and not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)
            and not any(ch in value for ch in ('?', '#', '\\'))
        )
    except ValueError:
        valid = False
    if not valid:
        logger.error('Ignoring invalid %s', name)
        return ''
    if allowed_hosts is not None and url.hostname not in allowed_hosts:
        logger.error('Ignoring %s: host is not in EDU_ROUTING_ALLOWED_HOSTS', name)
        return ''
    return value


@lru_cache(maxsize=8)
def _settings(primary_url, fallback_url, allowed, bounds):
    hosts = None if allowed is None else {h.strip().lower() for h in allowed.split(',') if h.strip()}
    if hosts is not None and not 1 <= len(hosts) <= 2:
        logger.error('Routing disabled: EDU_ROUTING_ALLOWED_HOSTS must name one or two hosts')
        return '', '', None

    primary = _endpoint('EDU_ROUTING_URL', primary_url, hosts)
    fallback = _endpoint('EDU_ROUTING_FALLBACK_URL', fallback_url, hosts)
    if primary and bounds:
        try:
            west, south, east, north = map(float, bounds.split(','))
            if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
                raise ValueError('Invalid bounds')
            return primary, fallback, (west, south, east, north)
        except ValueError:
            logger.error('Ignoring EDU_ROUTING_URL: invalid EDU_ROUTING_BOUNDS')
            primary = ''

    return primary, fallback, None


def routing_json(path, points, *, decode=None):
    primary, fallback, bounds = _settings(
        os.getenv('EDU_ROUTING_URL', ''),
        os.getenv('EDU_ROUTING_FALLBACK_URL', ''),
        os.getenv('EDU_ROUTING_ALLOWED_HOSTS'),
        os.getenv('EDU_ROUTING_BOUNDS', ''),
    )
    if primary and bounds is not None:
        west, south, east, north = bounds
        if not all(west <= p['longitude'] <= east and south <= p['latitude'] <= north for p in points):
            primary = ''
    for endpoint in dict.fromkeys(x for x in (primary, fallback) if x):
        timeout = 1.5 if endpoint.startswith('http://127.0.0.1:') else 5
        try:
            req = urllib.request.Request(endpoint + path, headers={'User-Agent': 'Arina-Taxi/1.0'}, method='GET')
            with _opener.open(req, timeout=timeout) as response:
                data = json.load(response)
            if isinstance(data, dict) and data.get('code') == 'Ok':
                result = data if decode is None else decode(data)
                if result is not None:
                    return result
        except (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, OverflowError):
            continue
    return None
