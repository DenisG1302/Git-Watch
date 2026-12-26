"""GitVerse publishes the repository and release data in its public HTML pages."""
import json
import re
from datetime import datetime
from urllib.parse import quote

from .clients import RemoteError, release_summary, valid_ref
from .gitrefs import GitRefs
from .hosts import repo_path, repo_url


class GitVerse(GitRefs):
    def _data(self, name, suffix, field):
        # Parse only JSON values. Never execute scripts or follow page-supplied URLs.
        page = self.raw('/' + repo_path(name) + suffix)
        try:
            blocks = re.findall(r'<script[^>]*>self\.__next_f\.push\((.*?)\)</script>',
                                page.decode('utf-8'), re.S)
            stream = ''.join(row[1] for row in map(json.loads, blocks) if row[0] == 1)
            def value(key):
                return json.JSONDecoder().raw_decode(stream.split('"' + key + '":', 1)[1])[0]
            info = value('repoInfo')
            if info['full_name'].lower() != repo_path(name).lower():
                raise self.invalid()
            return info if field == 'repoInfo' else value(field)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise self.invalid() from None

    def avatar_url(self, name):
        info = self._data(name, '/releases', 'repoInfo')
        return (info.get('owner') or {}).get('avatar_url') or ''

    def releases(self, name):
        items = {}
        total = None
        for page in range(1, 101):
            data = self._data(name, f'/releases?page={page}', 'releasesList')
            if (not isinstance(data, dict) or type(data.get('total')) is not int
                    or not isinstance(data.get('data'), list) or data['total'] < 0
                    or (total is not None and data['total'] != total)):
                raise self.invalid()
            total = data['total']
            for row in data['data']:
                if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] in items
                        or type(row.get('isDraft')) is not bool or type(row.get('isPrerelease')) is not bool):
                    raise self.invalid()
                items[row['id']] = None
                if row['isDraft'] or row.get('isAuthorizedOnly'):
                    continue
                tag = row.get('tagName')
                if not valid_ref(tag):
                    raise self.invalid()
                try:
                    date = datetime.fromisoformat(row.get('createdAt'))
                    if not date.tzinfo:
                        raise self.invalid()
                except (ValueError, TypeError):
                    raise self.invalid() from None
                notes = row.get('content') or ''
                if not isinstance(notes, str) or re.fullmatch(r'\$[a-z0-9]+', notes):
                    notes = ''
                items[row['id']] = (date, row['id'], {
                    'release_id':row['id'], 'published_at':row['createdAt'], 'tag':tag[:150],
                    'kind':'prerelease' if row['isPrerelease'] else 'release',
                    'summary':release_summary(row.get('title'), tag, notes),
                    'url':repo_url(name) + '/releases/tag/' + quote(tag, safe=''), 'downloads':[],
                })
            if len(items) == total:
                return [item[2] for item in sorted(v for v in items.values() if v)]
            if not data['data'] or len(items) > total:
                raise self.invalid()
        raise RemoteError('Не удалось получить все страницы ответа.')

    def details(self, name, old, new):
        result = super().details(name, old, new)
        try:
            rows = self._data(name, '/commits/branch', 'commits')['data']
            for row in rows:
                if row['sha'] == new:
                    commit = row['commit']
                    result['summary'] = str(commit.get('message') or '').partition('\n')[0][:450]
                    result['author'] = str((commit.get('author') or {}).get('name') or '')[:160]
                    break
        except (RemoteError, KeyError, AttributeError, TypeError):
            pass
        return result
