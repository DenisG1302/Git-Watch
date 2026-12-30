import html
import json
import re
import time
from urllib.parse import quote, unquote
import requests


from .hosts import (HOSTS, InputError, host_label, parse_repo, rate_key, repo_host, repo_path,
                    repo_url, uses_tags)


class RemoteError(Exception):
    def __init__(self, message, retry_at=0, status=0):
        super().__init__(message)
        self.retry_at = retry_at
        self.status = status


def valid_ref(name):
    return (isinstance(name, str) and not re.search(r'[\x00-\x20\x7f\\\ud800-\udfff]', name)
            and all(part not in ('', '.', '..') for part in name.split('/')))


def is_preview(tag):
    return bool(re.search(r'(?:^|[-._+\d])(?:alpha|beta|rc|pre|preview|dev|nightly|snapshot|canary)(?=$|[\d._+-])',
                          tag, re.I | re.ASCII))


def release_summary(title, tag, body):
    title = str(title or '').strip()
    notes = str(body or '').strip()
    if title and title != tag:
        notes = (title + '\n' + notes).strip()
    return notes[:1249] + '…' if len(notes) > 1250 else notes


def safe_link(url, prefix):
    return (isinstance(url, str) and len(url) <= 1024 and url.lower().startswith(prefix.lower())
            and not any(part in ('.', '..') for part in unquote(url).replace('\\','/').split('/'))
            and not any(c.isspace() or c in '"<>\\' for c in url))


def validate_repo(body):
    name = parse_repo(body.get('url', ''))
    interval = body.get('interval_minutes', 5)
    if type(interval) is not int or not 1 <= interval <= 1440:
        raise InputError('Интервал должен быть целым числом от 1 до 1440 минут.')
    mode = body.get('mode', 'all')
    branch = body.get('branch', '')
    if mode not in ('all', 'default', 'branch'):
        raise InputError('Выбери все ветки, основную или указанную ветку.')
    if not isinstance(branch, str):
        raise InputError('Укажи имя ветки.')
    branch = branch.strip() if mode == 'branch' else ''
    if mode == 'branch' and (not branch or len(branch) > 200 or any(ord(c) < 32 or c in ' ~^:?*[\\' for c in branch) or '..' in branch or '@{' in branch or branch.startswith('/') or branch.endswith(('/', '.', '.lock'))):
        raise InputError('Укажи корректное имя ветки, например main или feature/example.')
    return name, mode, branch, interval


def validate_display_name(value):
    if isinstance(value, str):
        value = value.strip()
        if len(value) <= 80 and not re.search(r'[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]', value):
            return value
    raise InputError('Имя отслеживания должно быть одной строкой до 80 символов.')


def tracking_options(body, previous=None):
    previous = previous or {}
    tracking = body.get('tracking', previous.get('tracking', 'releases'))
    prereleases = body.get('include_prereleases', bool(previous.get('include_prereleases')))
    if tracking not in ('commits', 'releases', 'both'):
        raise InputError('Выбери коммиты, релизы или оба варианта.')
    if type(prereleases) is not bool:
        raise InputError('Укажи, отслеживать ли предварительные релизы.')
    return tracking, prereleases and tracking != 'commits'


def release_record(name, row):
    """Keep published releases and download links on the original repository host."""
    invalid = RemoteError('Сервер вернул некорректный список релизов. Повторим проверку.')
    if repo_host(name) == 'gitee.com' and isinstance(row, dict):
        row = {**row, 'draft':row.get('draft', False), 'published_at':row.get('created_at')}
    if not isinstance(row, dict) or type(row.get('draft')) is not bool:
        raise invalid
    if row['draft']:
        return None
    tag = row.get('tag_name')
    if (type(row.get('id')) is not int or row['id'] <= 0 or type(row.get('prerelease')) is not bool
            or not valid_ref(tag) or not isinstance(row.get('published_at'), str)
            or not row['published_at'] or not isinstance(row.get('assets', []), list)):
        raise invalid
    base = repo_url(name) + '/releases/'
    downloads = []
    for asset in row.get('assets', []):
        if not isinstance(asset, dict) or asset.get('state', 'uploaded') != 'uploaded':
            continue
        url, label = asset.get('browser_download_url'), asset.get('name')
        if isinstance(label, str) and label and safe_link(url, base + 'download/'):
            downloads.append({'name':label[:80], 'url':url})
        if len(downloads) == 5:
            break
    notes = release_summary(row.get('name'), tag, row.get('body'))
    return {'release_id':row['id'], 'published_at':row['published_at'],
            'kind':'prerelease' if row['prerelease'] else 'release', 'tag':tag[:150],
            'summary':notes, 'url':base+'tag/'+quote(tag, safe=''), 'downloads':downloads}


class RepositoryClient:
    def __init__(self, store):
        self.store = store

    def metadata(self, name):
        data = self.get('/repos/' + repo_path(name))
        if not isinstance(data, dict) or not isinstance(data.get('full_name'), str):
            raise RemoteError('Сервер вернул некорректные данные репозитория.')
        return data

    def _pages(self, path, error):
        for page in range(1, 102):
            rows = self.get(f'{path}?{self.page_param}={self.page_size}&page={page}')
            if not isinstance(rows, list):
                raise RemoteError(error)
            yield from rows
            if len(rows) < self.page_size:
                return
        raise RemoteError('Не удалось получить все страницы ответа.')

    def releases(self, name):
        # A previously drafted release can be published out of ID order.
        releases = {}
        path = '/repos/' + repo_path(name) + '/releases'
        for row in self._pages(path, 'Сервер вернул некорректный список релизов. Повторим проверку.'):
            release = release_record(name, row)
            if release:
                releases[release['release_id']] = release
        return sorted(releases.values(), key=lambda r: (r['published_at'], r['release_id']))

    def _head(self, row):
        if (not isinstance(row, dict) or not isinstance(row.get('name'), str) or not row['name']
                or not isinstance(row.get('commit'), dict)
                or not isinstance(row['commit'].get(self.hash_field), str)
                or not re.fullmatch(r'[0-9a-f]{40,64}', row['commit'][self.hash_field])):
            raise RemoteError('Сервер вернул некорректный список веток.')
        return row['name'], row['commit'][self.hash_field]

    def heads(self, repo):
        path = '/repos/' + repo_path(repo['full_name']) + '/branches'
        if repo['mode'] != 'all':
            branch = repo['branch'] if repo['mode'] == 'branch' else self.metadata(repo['full_name']).get('default_branch')
            if not isinstance(branch, str) or not branch or branch in ('.', '..'):
                raise RemoteError('Сервер вернул некорректный список веток.')
            try:
                row = self.get(path + '/' + quote(branch, safe=''))
            except RemoteError as exc:
                if exc.status == 404:
                    # Distinguish a deleted branch from lost repository access.
                    self.metadata(repo['full_name'])
                    return {}
                raise
            name, sha = self._head(row)
            return {name:sha}
        rows = self._pages(path, 'Сервер вернул некорректный список веток.')
        return dict(self._head(row) for row in rows)

    def details(self, name, old, new):
        path = '/repos/' + repo_path(name)
        result = {'summary':'', 'author':'', 'commit_count':None, 'kind':'push'}
        try:
            data = self.get(path + self.commit_path + new)
            result['summary'] = data['commit']['message'].split('\n')[0][:450]
            result['author'] = (data.get('author') or {}).get('login') or data['commit']['author'].get('name','')
        except (RemoteError, KeyError, TypeError, AttributeError):
            return result
        if old:
            try:
                comparison = self.get(path + '/compare/' + old + '...' + new + self.compare_query)
                result['commit_count'] = comparison.get('total_commits')
                if comparison.get('status') in ('diverged', 'behind'):
                    result['kind'] = 'rewrite'
            except (RemoteError, AttributeError):
                pass
        return result


class GitHub(RepositoryClient):
    page_size = 100
    page_param = 'per_page'
    hash_field = 'sha'
    commit_path = '/commits/'
    compare_query = '?per_page=1'

    def get(self, path, token=None):
        rate = self.store.meta('github', {})
        if rate.get('retry_at', 0) > time.time():
            raise RemoteError('GitHub ограничил частоту запросов. Проверки продолжатся автоматически.', rate['retry_at'], 429)
        if token is None:
            token = self.store.settings()['github_token']
        headers = {'Accept':'application/vnd.github+json', 'User-Agent':'Git-Watch/1.0', 'X-GitHub-Api-Version':'2026-03-10'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        try:
            r = requests.get('https://api.github.com' + path, headers=headers, timeout=(8, 25))
        except requests.RequestException:
            raise RemoteError('Нет соединения с GitHub. Повторим проверку автоматически.') from None
        try:
            rate = {'remaining':int(r.headers.get('X-RateLimit-Remaining', '-1')), 'limit':int(r.headers.get('X-RateLimit-Limit','0')), 'reset':int(r.headers.get('X-RateLimit-Reset','0')), 'retry_at':0}
            if rate['remaining'] == 0:
                rate['retry_at'] = max(time.time()+30, rate['reset']+2)
            if r.status_code in (403, 429):
                rate['retry_at'] = max(rate['retry_at'], time.time()+max(60, int(r.headers.get('Retry-After','60'))))
            self.store.put_meta('github', rate)
        except (ValueError, TypeError):
            rate = {}
        if r.status_code == 401:
            raise RemoteError('GitHub не принял токен. Обнови его в настройках.', status=401)
        if r.status_code == 404:
            raise RemoteError('Репозиторий или ветка не найдены. Для приватного репозитория проверь доступ токена.', status=404)
        if r.status_code in (403, 429):
            raise RemoteError('GitHub ограничил запросы или доступ. Проверь разрешения токена; опрос возобновится автоматически.', rate.get('retry_at',time.time()+60), r.status_code)
        if r.status_code >= 400:
            raise RemoteError('GitHub временно не вернул данные. Повторим проверку.', status=r.status_code)
        try:
            return r.json()
        except ValueError:
            raise RemoteError('GitHub вернул некорректный ответ. Повторим проверку.') from None


class PublicClient:
    """Anonymous access to fixed origins. Do not follow links or inherit credentials."""
    api_prefix = ''

    def __init__(self, store, host):
        self.store = store
        self.host = host
        self.label = HOSTS[host][0]
        self.origin = 'https://' + {'bitbucket.org':'api.bitbucket.org'}.get(host, host)

    def invalid(self):
        return RemoteError(self.label + ' · Сервер вернул некорректный ответ.')

    def unavailable(self, status):
        return RemoteError(self.label + ' · Репозиторий или ветка не найдены или закрыты для публичного доступа.',
                           status=status)

    def _request(self, path, accept):
        key = rate_key(self.host)
        retry_at = self.store.meta(key, {}).get('retry_at', 0)
        limited = self.label + ' · Лимит запросов исчерпан. Проверки продолжатся автоматически.'
        if retry_at > time.time():
            raise RemoteError(limited, retry_at, 429)
        if not path.startswith('/') or path.startswith('//'):
            raise self.invalid()
        try:
            with requests.Session() as session:
                session.trust_env = False
                r = session.get(self.origin + self.api_prefix + path,
                                headers={'Accept':accept, 'User-Agent':'Git-Watch/1.0'},
                                allow_redirects=False, timeout=(8, 25))
        except requests.RequestException:
            raise RemoteError(self.label + ' · Нет соединения с сервером. Повторим проверку автоматически.') from None
        if r.status_code == 429:
            try:
                delay = int(r.headers.get('Retry-After', '60'))
            except ValueError:
                delay = 60
            retry_at = time.time() + max(1, min(86400, delay))
            self.store.put_meta(key, {'retry_at':retry_at})
            raise RemoteError(limited, retry_at, 429)
        if r.status_code in (401, 403, 404):
            raise self.unavailable(r.status_code)
        if r.status_code != 200:
            raise RemoteError(self.label + ' · Сервер временно не вернул данные. Повторим проверку.', status=r.status_code)
        return r

    def raw(self, path, accept='text/html'):
        return self._request(path, accept).content

    def page(self, path):
        r = self._request(path, 'application/json')
        try:
            return r.json(), r.headers
        except ValueError:
            raise self.invalid() from None

    def get(self, path):
        return self.page(path)[0]


class Forgejo(PublicClient, RepositoryClient):
    api_prefix = '/api/v1'
    page_size = 50
    page_param = 'limit'
    hash_field = 'id'
    commit_path = '/git/commits/'
    compare_query = ''


class Gitee(PublicClient, RepositoryClient):
    api_prefix = '/api/v5'
    page_size = 50
    page_param = 'per_page'
    hash_field = 'sha'
    commit_path = '/commits/'
    compare_query = ''


class Telegram:
    def __init__(self, proxies=None):
        self.proxies = proxies or {}

    def call(self, token, method, body):
        try:
            response = requests.post('https://api.telegram.org/bot'+token+'/'+method, json=body, proxies=self.proxies, timeout=(8, 35 if method == 'getUpdates' else 20))
            data = response.json()
        except (requests.RequestException, ValueError):
            raise RemoteError('Нет ответа от Telegram. Повторим автоматически.') from None
        if not data.get('ok'):
            status = data.get('error_code', response.status_code)
            messages = {401:'Telegram не принял токен бота.', 403:'Бот заблокирован. Открой чат и нажми «Запустить».', 409:'Токен бота уже используется другим приложением. Создай отдельного бота.', 429:'Telegram ограничил частоту сообщений. Отправка продолжится автоматически.'}
            delay = data.get('parameters',{}).get('retry_after', 0)
            raise RemoteError(messages.get(status,'Telegram не смог выполнить запрос. Проверь подключение.'), time.time()+delay if delay else 0, status)
        return data['result']


def repo_title(repo):
    label = repo.get('display_name')
    name = repo['full_name']
    if not label:
        return name.rsplit('/', 1)[-1]
    return f'{label} ({name})' if label != name else name


def event_text(event):
    esc = lambda s: html.escape(str(s), quote=True)
    host = host_label(event['full_name'])
    if event['kind'] in ('release', 'prerelease'):
        title = 'Новый релиз' if event['kind'] == 'release' else 'Предварительный релиз'
        tag_only = uses_tags(event['full_name'])
        if tag_only:
            title = 'Новый тег' if event['kind'] == 'release' else 'Предварительный тег'
        lines = [f'<b>{title}</b> · <code>{esc(event["tag"])}</code>', esc(repo_title(event))]
        if event['summary']:
            lines.append('\n' + esc(event['summary']))
        downloads = json.loads(event['downloads'])
        if downloads:
            lines.append('\n<b>Скачать</b>')
            for asset in downloads:
                lines.append(f'<a href="{esc(asset["url"])}">{esc(asset["name"])}</a>')
        action = 'Открыть тег' if tag_only else 'Открыть релиз'
        lines.append(f'\n<a href="{esc(event["url"])}">{action} на {host} →</a>')
        return '\n'.join(lines)
    titles = {'push':'Новый пуш', 'rewrite':'История ветки изменена', 'branch_created':'Новая ветка', 'branch_deleted':'Ветка удалена'}
    lines = ['<b>'+titles.get(event['kind'],'Изменения в репозитории')+'</b>', esc(repo_title(event)), 'Ветка: <code>'+esc(event['branch'])+'</code>']
    if event.get('commit_count') is not None:
        lines.append('Новых коммитов: '+str(event['commit_count']))
    if event.get('summary'):
        lines.append('\n'+esc(event['summary']))
    if event.get('author'):
        lines.append('Автор: '+esc(event['author'][:160]))
    if event.get('sha'):
        lines.append('Коммит: <code>'+esc(event['sha'][:8])+'</code>')
    lines.append(f'\n<a href="{esc(event["url"])}">Открыть изменения на {host} →</a>')
    return '\n'.join(lines)
