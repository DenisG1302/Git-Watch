import re
from datetime import datetime
from urllib.parse import quote

from .clients import PublicClient, RemoteError, is_preview, release_summary, valid_ref


class Bitbucket(PublicClient):
    # Anonymous access is limited to 60 requests per hour, shared across repositories.
    max_pages = 20
    page_size = 100

    def _path(self, name):
        return '/2.0/repositories/' + name.removeprefix(self.host + '/')

    def _head(self, ref):
        if (not isinstance(ref, dict) or not valid_ref(ref.get('name'))
                or not isinstance(ref.get('target'), dict)):
            raise self.invalid()
        sha = ref['target'].get('hash')
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', sha):
            raise self.invalid()
        return ref['name'], sha

    def metadata(self, name):
        data = self.get(self._path(name) + '?fields=full_name,mainbranch.name,description')
        if (not isinstance(data, dict) or not isinstance(data.get('full_name'), str)
                or (self.host + '/' + data['full_name']).lower() != name.lower()):
            raise self.invalid()
        main = data.get('mainbranch')
        if main is not None and (not isinstance(main, dict) or not valid_ref(main.get('name'))):
            raise self.invalid()
        return {'full_name':data['full_name'], 'description':data.get('description') or '',
                'default_branch':main['name'] if main else ''}

    def _refs(self, name, kind):
        path = self._path(name) + '/refs/' + kind
        url = path + f'?pagelen={self.page_size}&fields=size,next,values.name,values.target.hash'
        if kind == 'tags':
            url += ',values.date,values.message,values.target.date,values.target.message'
        visited, names = set(), set()
        total = None
        for _ in range(self.max_pages):
            if url in visited:
                raise self.invalid()
            visited.add(url)
            data = self.get(url)
            if (not isinstance(data, dict) or not isinstance(data.get('values'), list)
                    or len(data['values']) > self.page_size):
                raise self.invalid()
            size = data.get('size', total)
            if size is not None:
                if type(size) is not int or size < 0 or (total is not None and size != total):
                    raise self.invalid()
                if size > self.max_pages * self.page_size:
                    break
                total = size
            for row in data['values']:
                ref, sha = self._head(row)
                if ref in names:
                    raise self.invalid()
                names.add(ref)
                yield ref, sha, row
            link = data.get('next')
            if link is None:
                if total is not None and len(names) != total:
                    raise self.invalid()
                return
            # Keep the opaque pagination query, never change the origin or endpoint.
            if (not data['values'] or not isinstance(link, str)
                    or not link.startswith(self.origin + path + '?') or '#' in link):
                raise self.invalid()
            url = link.removeprefix(self.origin)
        if kind == 'branches':
            raise RemoteError('Слишком много веток. Выбери одну ветку для этого репозитория.')
        raise RemoteError('Не удалось получить все страницы ответа.')

    def check_branch(self, name, branch):
        if not valid_ref(branch):
            raise self.invalid()
        path = self._path(name) + '/refs/branches/' + quote(branch, safe='')
        ref, sha = self._head(self.get(path + '?fields=name,target.hash'))
        if ref != branch:
            raise self.invalid()
        return sha

    def heads(self, repo):
        name = repo['full_name']
        if repo['mode'] == 'all':
            return {ref:sha for ref, sha, _ in self._refs(name, 'branches')}
        if repo['mode'] == 'default':
            data = self.get(self._path(name) + '?fields=mainbranch.name,mainbranch.target.hash')
            if not isinstance(data, dict) or 'mainbranch' not in data:
                raise self.invalid()
            if data['mainbranch'] is None:
                return {}
            branch, sha = self._head(data['mainbranch'])
            return {branch:sha}
        branch = repo['branch']
        try:
            return {branch:self.check_branch(name, branch)}
        except RemoteError as exc:
            if exc.status != 404:
                raise
            self.metadata(name)  # Confirm repository access before reporting a deleted branch.
            return {}

    def releases(self, name):
        tags = []
        for tag, sha, row in self._refs(name, 'tags'):
            # Lightweight tags carry neither a tagger timestamp nor an annotation.
            date = row.get('date') or row['target'].get('date')
            notes = row.get('message') or row['target'].get('message') or ''
            try:
                stamp = datetime.fromisoformat(date)
            except (TypeError, ValueError):
                raise self.invalid() from None
            if stamp.tzinfo is None or not isinstance(notes, str):
                raise self.invalid()
            record = {'release_id':f'bitbucket:{tag}:{sha}', 'published_at':date, 'tag':tag[:150],
                      'kind':'prerelease' if is_preview(tag) else 'release',
                      'summary':release_summary('', tag, notes),
                      'url':'https://' + name + '/commits/tag/' + quote(tag, safe=''), 'downloads':[]}
            tags.append((stamp, tag, record))
        return [record for _, _, record in sorted(tags)]

    def details(self, name, old, new):
        path = self._path(name)
        result = {'summary':'', 'author':'', 'commit_count':None, 'kind':'push'}
        fields = 'hash,message,author.user.display_name,author.raw'
        commit = None
        if old:
            # One page covers normal pushes. Never count a truncated history as complete.
            query = f'/commits?include={new}&exclude={old}&pagelen={self.page_size}'
            try:
                data = self.get(path + query + '&fields=size,next,values.parents.hash,values.'
                                + fields.replace(',', ',values.'))
                rows = data['values']
                if not isinstance(rows, list):
                    raise self.invalid()
                commit = next((row for row in rows if row['hash'] == new), None)
                if not data.get('next') and (commit or not rows) and data.get('size', len(rows)) == len(rows):
                    result['commit_count'] = len(rows)
                    # A forward update includes at least one child of the previous tip.
                    if not any(p['hash'] == old for row in rows for p in row['parents']):
                        result['kind'] = 'rewrite'
                elif commit and data.get('next'):
                    if type(data.get('size')) is int and data['size'] > len(rows):
                        result['commit_count'] = data['size']
                    base = self.get(path + f'/merge-base/{new}..{old}?fields=hash')
                    if base['hash'] != old:
                        result['kind'] = 'rewrite'
            except RemoteError as exc:
                # The previous tip can disappear after a force-push.
                if commit is None and exc.status != 404:
                    return result
            except (KeyError, TypeError, AttributeError):
                pass
        try:
            if commit is None:
                commit = self.get(path + '/commit/' + new + '?fields=' + fields)
            result['summary'] = commit['message'].split('\n', 1)[0][:450]
            author = commit.get('author') or {}
            label = (author.get('user') or {}).get('display_name') or author.get('raw', '').split('<', 1)[0]
            result['author'] = label.strip()
        except (RemoteError, KeyError, TypeError, AttributeError):
            pass
        return result
