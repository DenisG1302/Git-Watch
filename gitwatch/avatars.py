"""Serve public avatars for owners visible on this dashboard."""
from collections import OrderedDict
import re
import threading
from time import monotonic

import requests

from .clients import GTAHUB_PREFIX


MAX_BYTES = 256 * 1024
MAX_ENTRIES = 96
TTL = 3600
SIGNATURES = {
    'image/png': (b'\x89PNG\r\n\x1a\n',),
    'image/jpeg': (b'\xff\xd8\xff',),
    'image/gif': (b'GIF87a', b'GIF89a'),
    'image/webp': (b'RIFF',),
}
AVATAR_URL = re.compile(r'https://avatars\.githubusercontent\.com/u/[0-9]{1,20}'
                        r'(?:\?[sv]=[0-9]{1,10}(?:&[sv]=[0-9]{1,10})?)?')
GTAHUB_AVATAR_URL = re.compile(r'(?:https://git\.gtahub\.st)?(/avatars/[0-9a-f]{32})')


def visible_owner(store, owner):
    if owner.startswith(GTAHUB_PREFIX):
        login = owner.removeprefix(GTAHUB_PREFIX)
        if login in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9._-]{1,40}', login):
            return False
    elif not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner):
        return False
    # Match the same recent history as Store.events(), even after a repository is removed.
    # Keep the host in the prefix and match underscores literally.
    prefix = owner.lower() + '/'
    with store.transaction() as db:
        return db.execute('''SELECT 1 FROM repos WHERE instr(lower(full_name), ?) = 1
            UNION ALL
            SELECT 1 FROM (SELECT full_name FROM events ORDER BY id DESC LIMIT 60)
            WHERE instr(lower(full_name), ?) = 1 LIMIT 1''', (prefix, prefix)).fetchone() is not None


def download(owner):
    # Isolate avatar requests from GitHub API credentials, .netrc and Telegram proxies.
    gtahub = owner.startswith(GTAHUB_PREFIX)
    url = f'https://{owner}.png' if gtahub else f'https://github.com/{owner}.png?size=160'
    deadline = monotonic() + 5
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({'Accept-Encoding':'identity', 'Accept':', '.join(SIGNATURES)})
        options = {'allow_redirects':False, 'stream':True, 'timeout':(1.5, 2)}
        with session.get(url, **options) as redirect:
            target = redirect.headers.get('Location', '')
            if redirect.status_code not in (301, 302, 303, 307, 308):
                return None
            if gtahub:
                match = GTAHUB_AVATAR_URL.fullmatch(target)
                if not match:
                    return None
                target = 'https://git.gtahub.st' + match[1]
            elif not AVATAR_URL.fullmatch(target):
                return None
        with session.get(target, **options) as response:
            mime = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
            if response.status_code != 200 or mime not in SIGNATURES:
                return None
            if (response.headers.get('Content-Encoding', 'identity').lower() != 'identity'
                    or int(response.headers.get('Content-Length', 0)) > MAX_BYTES):
                return None
            data = bytearray()
            for chunk in response.iter_content(16384):
                if len(data) + len(chunk) > MAX_BYTES or monotonic() > deadline:
                    return None
                data.extend(chunk)
            if not data.startswith(SIGNATURES[mime]) or (mime == 'image/webp' and data[8:12] != b'WEBP'):
                return None
            return mime, bytes(data)


class AvatarCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.entries = OrderedDict()
        self.loading = set()

    def get(self, owner):
        key = owner.lower()
        with self.lock:
            expires, image = self.entries.get(key, (0, None))
            if expires > monotonic():
                self.entries.move_to_end(key)
                return image
            # Keep two of the eight Waitress workers available for dashboard requests.
            if key in self.loading or len(self.loading) >= 6:
                raise BlockingIOError
            self.loading.add(key)
        image = None
        try:
            image = download(key)
        except (requests.RequestException, ValueError):
            pass
        finally:
            with self.lock:
                self.loading.remove(key)
                self.entries[key] = (monotonic() + (TTL if image else 120), image)
                self.entries.move_to_end(key)
                if len(self.entries) > MAX_ENTRIES:
                    self.entries.popitem(last=False)
        return image
