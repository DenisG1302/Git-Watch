"""Serve public avatars for owners visible on this dashboard."""
from collections import OrderedDict
import re
import threading
from time import monotonic
from urllib.parse import quote

import requests

from .clients import RemoteError
from .gitflic import AVATAR as GITFLIC_AVATAR
from .hosts import GITHUB, GTAHUB, HOSTS, InputError, qualified_name, repo_host, repo_path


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
IMAGE_NAME = r'[A-Za-z0-9_-][A-Za-z0-9._-]{0,255}\.(?i:png|jpe?g|gif|webp)'
BITBUCKET_URL = re.compile(r'https://bitbucket-assetroot\.s3\.amazonaws\.com/c/photos/'
                           r'[0-9]{4}/[A-Za-z]{3}/[0-9]{2}/' + IMAGE_NAME)
GITEE_URL = re.compile(r'https://foruda\.gitee\.com/avatar/[0-9]{1,24}/' + IMAGE_NAME)
GITLAB_PATH = re.compile(r'/uploads/-/system/(?:group|user)/avatar/[0-9]{1,20}/'
                         + IMAGE_NAME + r'(?:\?v=[0-9]{1,20})?')


def visible_owner(store, owner):
    """Return a validated repository with this exact owner, preserving its original case."""
    if not owner.isascii() or len(owner) > 292:
        return None
    key = owner.lower()
    # Up to 100 tracked repositories and the same recent history as Store.events().
    with store.transaction() as db:
        rows = db.execute('''SELECT full_name FROM repos UNION ALL
            SELECT full_name FROM (SELECT full_name FROM events ORDER BY id DESC LIMIT 60)''')
        for (name,) in rows:
            if name.rpartition('/')[0].lower() != key:
                continue
            host = repo_host(name)
            try:
                if host in HOSTS and qualified_name(repo_path(name), host) == name:
                    return name
            except InputError:
                continue
    return None


def _redirect(session, url, options):
    with session.get(url, **options) as response:
        if response.status_code in (301, 302, 303, 307, 308):
            return response.headers.get('Location', '')
    return ''


def _gitlab_url(api, login):
    try:
        data = api.get('/api/v4/groups/' + quote(login, safe='') + '?with_projects=false')
    except RemoteError as exc:
        if exc.status != 404 or '/' in login:
            return None
        users = api.get('/api/v4/users?username=' + quote(login, safe=''))
        if not isinstance(users, list) or len(users) != 1 or not isinstance(users[0], dict):
            return None
        data = users[0]
        if not isinstance(data.get('username'), str) or data['username'].lower() != login.lower():
            return None
    url = data.get('avatar_url') if isinstance(data, dict) else None
    origin = 'https://' + api.host
    path = url.removeprefix(origin) if isinstance(url, str) else ''
    return origin + path if GITLAB_PATH.fullmatch(path) else None


def _avatar_url(session, options, owner, watcher, name):
    if '/' not in owner:
        target = _redirect(session, f'https://github.com/{owner}.png?size=160', options)
        return target if AVATAR_URL.fullmatch(target) else None
    host, _, login = owner.partition('/')
    if host not in HOSTS:
        return None
    kind = HOSTS[host][1]
    if kind == 'forgejo':
        path = _redirect(session, f'https://{owner}.png', options).removeprefix('https://' + host)
        return 'https://' + host + path if re.fullmatch(r'/avatars/[0-9a-f]{32}', path) else None
    if kind == 'bitbucket':
        target = _redirect(session, f'https://bitbucket.org/workspaces/{login}/avatar/', options)
        return target if BITBUCKET_URL.fullmatch(target) else None
    if not watcher or not name or kind == 'sourcehut':
        return None
    api = watcher.source(name)
    if getattr(api, 'host', None) != host:
        return None
    if kind == 'gitlab':
        return _gitlab_url(api, login)
    if kind == 'gitee':
        data = api.get('/repos/' + repo_path(name))
        account = data.get('owner') if isinstance(data, dict) else None
        url = account.get('avatar_url') if isinstance(account, dict) else None
        return url if isinstance(url, str) and GITEE_URL.fullmatch(url) else None
    if kind in ('gitflic', 'gitverse'):
        url = api.avatar_url(name)
        if not isinstance(url, str):
            return None
        if kind == 'gitflic':
            match = GITFLIC_AVATAR.fullmatch(url)
            return 'https://gitflic.ru' + match[1] if match else None
        if re.fullmatch(r'https://gitverse\.ru/avatars/[0-9a-f]{32}(?:[0-9a-f]{32})?', url):
            return url


def download(owner, watcher=None, name=None):
    # Isolate avatar requests from GitHub API credentials, .netrc and Telegram proxies.
    deadline = monotonic() + 5
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({'Accept-Encoding':'identity', 'Accept':', '.join(SIGNATURES)})
        options = {'allow_redirects':False, 'stream':True, 'timeout':(1.5, 2)}
        target = _avatar_url(session, options, owner, watcher, name)
        if not target or monotonic() > deadline:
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
    def __init__(self, watcher=None):
        self.watcher = watcher
        self.lock = threading.Lock()
        self.entries = OrderedDict()
        self.loading = set()

    def get(self, owner, name=None):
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
            canonical = name.rpartition('/')[0] if name and repo_host(name) not in (GITHUB, GTAHUB) else key
            image = download(canonical, self.watcher, name)
        except (requests.RequestException, ValueError, RemoteError):
            pass
        finally:
            with self.lock:
                self.loading.remove(key)
                self.entries[key] = (monotonic() + (TTL if image else 120), image)
                self.entries.move_to_end(key)
                if len(self.entries) > MAX_ENTRIES:
                    self.entries.popitem(last=False)
        return image
