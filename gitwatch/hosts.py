"""Known HTTPS origins. Never turn arbitrary form input into a network target."""
import re
from urllib.parse import quote


class InputError(ValueError):
    pass


GITHUB = 'github.com'
GTAHUB = 'git.gtahub.st'
HOSTS = {
    GITHUB: ('GitHub', 'github'),
    'gitlab.com': ('GitLab', 'gitlab'),
    'gitflic.ru': ('GitFlic', 'gitflic'),
    'gitverse.ru': ('GitVerse', 'gitverse'),
    'bitbucket.org': ('Bitbucket', 'bitbucket'),
    'codeberg.org': ('Codeberg', 'forgejo'),
    'gitea.com': ('Gitea', 'forgejo'),
    'gitee.com': ('Gitee', 'gitee'),
    'git.sr.ht': ('SourceHut', 'sourcehut'),
    GTAHUB: ('GTA HUB', 'forgejo'),
    'git.vilocity.xyz': ('Vilocity', 'forgejo'),
    'projects.blender.org': ('Blender', 'forgejo'),
    'invent.kde.org': ('KDE Invent', 'gitlab'),
    'gitlab.gnome.org': ('GNOME', 'gitlab'),
    'gitlab.freedesktop.org': ('freedesktop.org', 'gitlab'),
    'salsa.debian.org': ('Debian Salsa', 'gitlab'),
    'gitlab.alpinelinux.org': ('Alpine Linux', 'gitlab'),
    'gitlab.archlinux.org': ('Arch Linux', 'gitlab'),
    'gitlab.wikimedia.org': ('Wikimedia', 'gitlab'),
    'gitlab.xfce.org': ('Xfce', 'gitlab'),
}
TAG_ONLY = {'bitbucket', 'sourcehut'}
BAD_URL = 'Укажи ссылку на репозиторий с поддерживаемой площадки.'


def repo_host(name):
    """Keep existing GitHub keys as owner/repo, qualify every other host."""
    return GITHUB if name.count('/') == 1 else name.partition('/')[0]


def repo_path(name):
    path = name if repo_host(name) == GITHUB else name.partition('/')[2]
    return path.removeprefix('project/') if repo_host(name) == 'gitflic.ru' else path


def repo_url(name):
    return 'https://' + (GITHUB + '/' + name if repo_host(name) == GITHUB else name)


def host_label(name):
    return HOSTS[repo_host(name)][0]


def uses_tags(name):
    return HOSTS[repo_host(name)][1] in TAG_ONLY


def rate_key(host):
    return {GITHUB:'github', GTAHUB:'gtahub'}.get(host, 'rate:' + host)


def qualified_name(path, host):
    """Validate API-supplied paths too. A response cannot change its origin."""
    kind = HOSTS[host][1]
    parts = path.split('/')
    if len(parts) < 2 or (len(parts) != 2 and kind != 'gitlab'):
        raise InputError(BAD_URL)
    if kind == 'sourcehut':
        if not parts[0].startswith('~'):
            raise InputError(BAD_URL)
        parts[0] = parts[0][1:]
    if any(p in ('.','..') or not re.fullmatch(r'[A-Za-z0-9._-]{1,100}', p) for p in parts):
        raise InputError(BAD_URL)
    if kind == 'github' and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', parts[0]):
        raise InputError(BAD_URL)
    if kind == 'forgejo' and len(parts[0]) > 40:
        raise InputError(BAD_URL)
    if kind == 'gitlab' and '-' in parts:
        raise InputError(BAD_URL)
    prefix = '' if host == GITHUB else host + ('/project/' if kind == 'gitflic' else '/')
    if len(prefix + path) > 292:
        raise InputError(BAD_URL)
    return prefix + path


def parse_repo(value):
    if not isinstance(value, str) or len(value) > 300:
        raise InputError(BAD_URL)
    value = value.strip().removesuffix('/')
    scheme = value[:8].lower() == 'https://'
    if scheme:
        value = value[8:]
    host, _, path = value.partition('/')
    host = host.lower()
    if host not in HOSTS:
        if scheme:
            raise InputError(BAD_URL)
        host, path = GITHUB, value
    kind = HOSTS[host][1]
    if kind == 'gitflic':
        if not path.startswith('project/'):
            raise InputError(BAD_URL)
        path = path[8:]
    suffix = {'gitlab':'/-/releases', 'gitflic':'/release', 'sourcehut':'/refs',
              'bitbucket':'/src'}.get(kind, '/releases')
    if path.count('/') >= 2 and path.endswith(suffix):
        path = path[:-len(suffix)]
    return qualified_name(path.removesuffix('.git'), host)


def change_url(repo, old, new):
    base = repo['url']
    kind = HOSTS[repo_host(repo['full_name'])][1]
    if kind == 'gitlab':
        base += '/-'
    if not new:
        return base + {'sourcehut':'/refs', 'gitflic':'/branch'}.get(kind, '/branches')
    if kind == 'bitbucket':
        return base + (f'/branches/compare/{new}..{old}' if old else '/commits/' + new)
    if old and kind in ('github', 'gitlab', 'forgejo'):
        return base + '/compare/' + old + '...' + new
    return base + '/commit/' + new


def version_url(repo):
    base = repo['url']
    tag = quote(repo['latest_tag'], safe='')
    kind = HOSTS[repo_host(repo['full_name'])][1]
    if kind == 'gitflic':
        # GitFlic links to a release UUID instead of the tag.
        key = repo['latest_release'].partition(':')[2]
        return base + '/release' + ('/' + key if re.fullmatch('[a-fA-F0-9-]{36}', key) else '')
    prefix = {'gitlab':'/-/releases/', 'bitbucket':'/commits/tag/', 'sourcehut':'/refs/'}.get(kind, '/releases/tag/')
    return base + prefix + tag
