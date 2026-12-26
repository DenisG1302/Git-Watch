import re
from datetime import timezone
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import quote
from xml.etree import ElementTree as ET

from .clients import RemoteError, is_preview, release_summary, valid_ref
from .gitrefs import GitRefs
from .hosts import repo_path, repo_url


class _FeedBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ET.ParseError('RSS feeds must not declare a DTD')


class SourceHut(GitRefs):
    def _feed(self, name, section):
        path = '/' + repo_path(name) + '/' + section + '/rss.xml'
        data = self.raw(path, 'application/rss+xml')
        try:
            root = ET.fromstring(data, parser=ET.XMLParser(target=_FeedBuilder()))
        except (ET.ParseError, LookupError, ValueError):
            raise self.invalid() from None
        if root.tag != 'rss' or len(root.findall('channel')) != 1:
            raise self.invalid()
        return root.findall('channel/item')

    def releases(self, name):
        # SourceHut publishes its 20 most recent tags, newest first.
        tags = {}
        base = repo_url(name) + '/refs/'
        for item in reversed(self._feed(name, 'refs')):
            tag = item.findtext('title')
            if not valid_ref(tag) or tag in tags:
                raise self.invalid()
            url = base + quote(tag, safe='')
            if item.findtext('link') not in (url, base + tag):
                raise self.invalid()
            try:
                date = parsedate_to_datetime(item.findtext('pubDate', ''))
                if date.tzinfo is None:  # RFC 2822 -0000 denotes UTC.
                    date = date.replace(tzinfo=timezone.utc)
                published = date.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                raise self.invalid() from None
            tags[tag] = {'release_id':f'sourcehut:{tag}:{published}', 'published_at':published,
                         'kind':'prerelease' if is_preview(tag) else 'release', 'tag':tag[:150],
                         'summary':release_summary('', tag, item.findtext('description')),
                         'url':url, 'downloads':[]}
        return sorted(tags.values(), key=lambda r:r['published_at'])

    def details(self, name, old, new):
        result = super().details(name, old, new)
        if not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', new):
            return result
        # Anchor the log to this branch's exact tip. RSS lacks the parent graph
        # needed for an accurate commit count or force-push detection.
        try:
            items = self._feed(name, 'log/' + new)
        except RemoteError:
            return result
        url = repo_url(name) + '/commit/' + new
        for item in items:
            if item.findtext('link') == url:
                result['summary'] = item.findtext('title', '').partition('\n')[0][:450]
                result['author'] = parseaddr(item.findtext('author', ''))[0][:160]
                break
        return result
