"""Anonymous GitFlic access through the public project pages and their JSON feeds."""
from html.parser import HTMLParser
import re

from .clients import PublicClient, RemoteError, release_summary, valid_ref


UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
AVATAR = re.compile(r'(?:https://gitflic\.ru)?(/upload/(?:img|-/'
                    rf'(?:user|team|company)/{UUID}/avatar)/{UUID}\.(?:png|jpe?g|gif|webp))')
PAGER = re.compile(r'\s*\{\s*totalPages:\s*(\d{1,8})\s*,\s*number:\s*(\d{1,8})\s*\}\s*')


class _Page(HTMLParser):
    """Read only GitFlic's project metadata and the marked release fields."""
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.profile = ''
        self.listing = False
        self.pager = None
        self.rows = []
        self.row = None
        self.notes = []
        self.files = []
        self.tag = ''
        self.field = ''
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = {k:v or '' for k, v in attrs}
        marker = attrs.get('data-testid')
        classes = attrs.get('class', '').split()
        if self.depth:
            if tag == 'div':
                self.depth += 1
            elif tag in ('p', 'li', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
                self.notes.append('\n')
        elif tag == 'meta':
            key = attrs.get('name') or attrs.get('property')
            if key in ('ownerAlias', 'projectAlias', 'defaultBranch', 'description', 'og:image'):
                self.meta[key] = attrs.get('content', '')
        elif tag == 'a' and marker == 'project-owner':
            self.profile = attrs.get('href', '')
        elif tag == 'section' and 'release-page' in classes:
            self.listing = True
        elif self.listing:
            if tag == 'li' and 'branch-title' not in classes:
                self.row = {}
                self.rows.append(self.row)
            elif tag == 'pagination':
                self.pager = PAGER.fullmatch(attrs.get(':pager', ''))
            elif self.row is not None:
                if marker == 'release-list-title' and tag == 'a':
                    self.row['href'] = attrs.get('href', '')
                    self.field = 'title'
                elif marker == 'release-list-tag' and tag == 'span':
                    self.field = 'tag'
                elif tag == 'span' and 'badge' in classes:
                    self.field = 'badge'
        elif tag == 'div' and marker == 'release-description':
            self.depth = 1
        elif tag == 'span' and marker == 'release-tag-name':
            self.field = 'release-tag'
        elif tag == 'a' and marker == 'release-file':
            self.files.append([attrs.get('href', ''), ''])
            self.field = 'file'

    def handle_data(self, data):
        if self.depth:
            self.notes.append(data)
        elif self.field == 'release-tag':
            self.tag += data
        elif self.field == 'file':
            self.files[-1][1] += data
        elif self.field and self.row is not None:
            self.row[self.field] = self.row.get(self.field, '') + data

    def handle_endtag(self, tag):
        if self.depth:
            if tag == 'div':
                self.depth -= 1
        elif tag in ('a', 'span'):
            self.field = ''
        elif tag == 'li':
            self.row = None
        elif tag == 'section':
            self.listing = False


class GitFlic(PublicClient):
    page_size = 100
    max_pages = 100

    def _path(self, name):
        return name.lower().removeprefix(self.host)

    def _html(self, path):
        page = _Page()
        try:
            page.feed(self.raw(path).decode('utf-8'))
            page.close()
        except (ValueError, AssertionError):
            raise self.invalid() from None
        return page

    def _project(self, name, suffix):
        page = self._html(self._path(name) + suffix)
        owner = page.meta.get('ownerAlias')
        project = page.meta.get('projectAlias')
        if not owner or not project or f'{self.host}/project/{owner}/{project}'.lower() != name.lower():
            raise self.invalid()
        return page

    def metadata(self, name):
        meta = self._project(name, '/branch').meta
        if 'defaultBranch' not in meta:
            raise self.invalid()
        return {'full_name':meta['ownerAlias'] + '/' + meta['projectAlias'],
                'default_branch':meta['defaultBranch'], 'description':meta.get('description', '')}

    def avatar_url(self, name):
        page = self._project(name, '/branch')
        owner = page.meta['ownerAlias']
        if page.profile not in (f'/user/{owner}', f'/team/{owner}', f'/company/{owner}'):
            return ''
        match = AVATAR.fullmatch(self._html(page.profile).meta.get('og:image', ''))
        return 'https://' + self.host + match[1] if match else ''

    def _head(self, row):
        if (not isinstance(row, dict) or not valid_ref(row.get('name'))
                or not isinstance(row.get('lastCommit'), dict)
                or not isinstance(row['lastCommit'].get('hash'), str)
                or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', row['lastCommit']['hash'])):
            raise self.invalid()
        return row['name'], row['lastCommit']['hash']

    def heads(self, repo):
        path = '/api' + self._path(repo['full_name']) + '/branch'
        if repo['mode'] == 'default':
            branch, sha = self._head(self.get(path + '/default'))
            return {branch:sha}
        selected = repo['branch'] if repo['mode'] == 'branch' else None
        heads = {}
        total = None
        for number in range(self.max_pages):
            data = self.get(f'{path}/all?page={number}&size={self.page_size}')
            if not isinstance(data, dict) or not isinstance(data.get('page'), dict):
                raise self.invalid()
            page = data['page']
            if (any(type(page.get(key)) is not int for key in ('size', 'totalElements', 'number', 'totalPages'))
                    or page['number'] != number or page['size'] <= 0 or page['totalElements'] < 0
                    or page['totalPages'] != (page['totalElements'] + page['size'] - 1) // page['size']
                    or (total is not None and total != page['totalElements'])):
                raise self.invalid()
            total = page['totalElements']
            if not selected and page['totalPages'] > self.max_pages:
                raise RemoteError('Слишком много веток. Выбери одну ветку для этого репозитория.')
            embedded = data.get('_embedded', {})
            rows = embedded.get('branchModelList', []) if isinstance(embedded, dict) else None
            if not isinstance(rows, list) or len(rows) != min(page['size'], total - len(heads)):
                raise self.invalid()
            for row in rows:
                branch, sha = self._head(row)
                if branch in heads:
                    raise self.invalid()
                if selected == branch:
                    return {branch:sha}
                heads[branch] = sha
            if len(heads) == total:
                return {} if selected else heads
        raise RemoteError('Не удалось получить все страницы ответа.')

    def check_branch(self, name, branch):
        heads = self.heads({'full_name':name, 'mode':'branch', 'branch':branch})
        if branch not in heads:
            raise self.unavailable(404)
        return heads[branch]

    def details(self, name, old, new):
        # GitFlic's public comparison returns a file diff without ancestry or a commit count.
        result = {'summary':'', 'author':'', 'commit_count':None, 'kind':'push'}
        try:
            row = self.get('/api' + self._path(name) + '/commit/' + new)
        except RemoteError:
            return result
        if isinstance(row, dict) and row.get('hash') == new:
            message = row.get('shortMessage') or row.get('message')
            if isinstance(message, str):
                result['summary'] = message.partition('\n')[0][:450]
            for field, key in (('user', 'username'), ('authorIdent', 'name')):
                author = row.get(field)
                if isinstance(author, dict) and isinstance(author.get(key), str) and author[key]:
                    result['author'] = author[key]
                    break
        return result

    def releases(self, name):
        # Public pages give relative timestamps. Request chronological order from GitFlic.
        suffix = f'/release?sort=TIME&direction=ASC&size={self.page_size}'
        path = self._path(name) + '/release/'
        releases = {}
        pages = None
        for number in range(self.max_pages):
            page = self._project(name, f'{suffix}&page={number}')
            if not page.pager or page.listing or int(page.pager[2]) != number:
                raise self.invalid()
            if pages is not None and int(page.pager[1]) != pages:
                raise self.invalid()
            pages = int(page.pager[1])
            if pages > self.max_pages:
                break
            if pages == 0:
                if any(page.rows):
                    raise self.invalid()
                return []
            if (not page.rows or len(page.rows) > self.page_size
                    or (number + 1 < pages and len(page.rows) != self.page_size)):
                raise self.invalid()
            for row in page.rows:
                href = row.get('href', '')
                key = href.removeprefix(path)
                tag = row.get('tag', '').strip()
                badge = row.get('badge', '').strip().casefold()
                if (not href.startswith(path) or not re.fullmatch(UUID, key) or key in releases or not tag):
                    raise self.invalid()
                if badge in ('релиз', 'release'):
                    kind = 'release'
                elif badge in ('предварительный релиз', 'пререлиз', 'пре-релиз', 'предрелиз',
                               'предварительная версия', 'pre-release', 'prerelease'):
                    kind = 'prerelease'
                else:
                    raise self.invalid()
                title = row.get('title', '').strip()
                releases[key] = {'release_id':key, 'published_at':'', 'kind':kind, 'tag':tag[:150],
                                 'summary':release_summary(title, tag, ''),
                                 'url':'https://' + self.host + href, 'downloads':[]}
            if number + 1 == pages:
                return list(releases.values())
        raise RemoteError('Не удалось получить все страницы ответа.')

    def enrich_release(self, name, release):
        """Only fetch a detail page for a new notification. Keep the list entry on errors."""
        suffix = '/release/' + release['release_id']
        try:
            page = self._project(name, suffix)
        except RemoteError:
            return release
        if page.tag.strip()[:150] != release['tag'] or page.depth:
            return release
        path = self._path(name) + suffix
        downloads = []
        for href, label in page.files:
            if re.fullmatch(re.escape(path) + '/' + UUID + '/download', href) and label.strip():
                downloads.append({'name':label.strip()[:80], 'url':'https://' + self.host + href})
            if len(downloads) == 5:
                break
        notes = release_summary(release['summary'], release['tag'], ''.join(page.notes))
        return {**release, 'summary':notes, 'downloads':downloads}
