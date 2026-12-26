import re
from datetime import datetime, timezone
from urllib.parse import quote

from .clients import PublicClient, RemoteError, is_preview, release_summary, safe_link, valid_ref


class GitLab(PublicClient):
    """Public GitLab v4 API, including projects in nested groups."""

    page_size = 100
    max_pages = 100

    def _project(self, name):
        return '/api/v4/projects/' + quote(name.removeprefix(self.host + '/'), safe='')

    def metadata(self, name):
        data = self.get(self._project(name))
        if not isinstance(data, dict) or not isinstance(data.get('path_with_namespace'), str):
            raise self.invalid()
        path = data['path_with_namespace']
        branch = data.get('default_branch', '')
        if ((self.host + '/' + path).lower() != name.lower()
                or (branch is not None and not valid_ref(branch))):
            raise self.invalid()
        return {'full_name':path, 'default_branch':branch, 'description':data.get('description') or ''}

    def _pages(self, path, *, branches=False):
        error = ('Слишком много веток. Выбери одну ветку для этого репозитория.' if branches
                 else 'Не удалось получить все страницы ответа.')
        count = 0
        expected = None
        for page in range(1, self.max_pages + 2):
            rows, headers = self.page(f'{path}?per_page={self.page_size}&page={page}')
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise self.invalid()
            headers = {k.lower():v for k, v in headers.items()}
            try:
                total = int(headers['x-total']) if headers.get('x-total') else expected
                pages = int(headers.get('x-total-pages') or 0)
            except (TypeError, ValueError):
                raise self.invalid() from None
            count += len(rows)
            if expected is not None and total != expected:
                raise self.invalid()
            expected = total
            if pages > self.max_pages or max(count, total or 0) > self.max_pages * self.page_size:
                raise RemoteError(error)
            following = headers.get('x-next-page')
            if (headers.get('x-page', str(page)) != str(page)
                    or following not in (None, '', str(page + 1))):
                raise self.invalid()
            yield from rows
            # Some installations omit pagination headers. Never follow a server-supplied URL.
            if following or pages > page or 'rel="next"' in headers.get('link', ''):
                if not rows:
                    raise self.invalid()
                continue
            if following is not None or pages or len(rows) < self.page_size or count == total:
                if total is not None and total != count:
                    raise self.invalid()
                return
        raise RemoteError(error)

    def _head(self, row):
        if (not isinstance(row, dict) or not valid_ref(row.get('name'))
                or not isinstance(row.get('commit'), dict)):
            raise self.invalid()
        sha = row['commit'].get('id')
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', sha):
            raise self.invalid()
        return row['name'], sha

    def check_branch(self, name, branch):
        if not valid_ref(branch):
            raise self.invalid()
        path = self._project(name) + '/repository/branches/' + quote(branch, safe='')
        returned, sha = self._head(self.get(path))
        if returned != branch:
            raise self.invalid()
        return sha

    def heads(self, repo):
        name = repo['full_name']
        if repo['mode'] == 'all':
            rows = self._pages(self._project(name) + '/repository/branches', branches=True)
            heads = {}
            for row in rows:
                branch, sha = self._head(row)
                if branch in heads:
                    raise self.invalid()
                heads[branch] = sha
            return heads
        branch = repo['branch'] if repo['mode'] == 'branch' else self.metadata(name)['default_branch']
        if repo['mode'] == 'default' and branch is None:
            return {}
        try:
            return {branch:self.check_branch(name, branch)}
        except RemoteError as exc:
            if exc.status != 404:
                raise
            self.metadata(name)  # Lost project access must not generate a branch deletion.
            return {}

    def releases(self, name):
        now = datetime.now(timezone.utc)
        releases = {}
        for row in self._pages(self._project(name) + '/releases'):
            if row.get('upcoming_release') is True:
                continue
            tag = row.get('tag_name')
            created = row.get('created_at', '')
            assets = row.get('assets', {})
            if (not valid_ref(tag) or not isinstance(created, str)
                    or not isinstance(row.get('upcoming_release', False), bool)
                    or not isinstance(assets, dict) or not isinstance(assets.get('links', []), list)):
                raise self.invalid()
            try:
                published = datetime.fromisoformat(row.get('released_at'))
                if published > now:
                    continue
            except (TypeError, ValueError):
                raise self.invalid() from None
            url = 'https://' + name + '/-/releases/' + quote(tag, safe='')
            downloads = []
            for asset in assets.get('links', []):
                if not isinstance(asset, dict):
                    continue
                link = asset.get('direct_asset_url') or asset.get('url')
                label = asset.get('name')
                if isinstance(label, str) and label and safe_link(link, url + '/downloads/'):
                    downloads.append({'name':label[:80], 'url':link})
                    if len(downloads) == 5:
                        break
            # GitLab exposes no release ID. A deleted tag can later be released again.
            key = f'gitlab:{created}:{tag}'
            releases[key] = (published, key, {
                'release_id':key, 'published_at':row['released_at'], 'tag':tag[:150],
                'kind':'prerelease' if is_preview(tag) else 'release',
                'summary':release_summary(row.get('name'), tag, row.get('description')),
                'url':url, 'downloads':downloads,
            })
        return [record for _, _, record in sorted(releases.values())]

    def details(self, name, old, new):
        path = self._project(name) + '/repository'
        result = {'summary':'', 'author':'', 'commit_count':None, 'kind':'push'}
        commit = None
        if old:
            # A revision range includes the new commit and avoids downloading file diffs.
            try:
                rows = self.get(f'{path}/commits?ref_name={old}..{new}&per_page={self.page_size}')
                if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
                    commit = next((row for row in rows if row.get('id') == new), None)
                    if len(rows) >= self.page_size:
                        # A full page may be truncated. Check ancestry without guessing a count.
                        base = self.get(f'{path}/merge_base?refs[]={old}&refs[]={new}')
                        if isinstance(base, dict) and base.get('id') and base['id'] != old:
                            result['kind'] = 'rewrite'
                    elif commit or not rows:
                        result['commit_count'] = len(rows)
                        # Every forward path has a first commit whose parent is the old tip.
                        if all(isinstance(row.get('parent_ids'), list) and old not in row['parent_ids']
                               for row in rows):
                            result['kind'] = 'rewrite'
            except RemoteError:
                pass
        if not commit:
            try:
                commit = self.get(f'{path}/commits/{new}?stats=false')
            except RemoteError:
                return result
        if isinstance(commit, dict):
            message = commit.get('message') or commit.get('title')
            if isinstance(message, str):
                result['summary'] = message.partition('\n')[0][:450]
            if isinstance(commit.get('author_name'), str):
                result['author'] = commit['author_name']
        return result
