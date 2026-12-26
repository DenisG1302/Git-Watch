import unittest
from unittest.mock import Mock

from gitwatch.clients import RemoteError
from gitwatch.sourcehut import SourceHut


NAME = 'git.sr.ht/~team/project'
BASE = 'https://' + NAME
OLD, NEW = 'a' * 40, 'b' * 40


def feed(*items):
    return ('<rss version="2.0"><channel>' + ''.join(items) + '</channel></rss>').encode()


def tag(title, date='Tue, 07 Jul 2026 09:07:05 +0200'):
    return (f'<item><title>{title}</title><link>{BASE}/refs/{title}</link>'
            f'<pubDate>{date}</pubDate><description>Notes &amp; fixes</description></item>')


def commit(sha, title):
    return (f'<item><title>{title}</title><link>{BASE}/commit/{sha}</link>'
            '<author>dev@example.org (Developer)</author></item>')


class SourceHutTests(unittest.TestCase):
    def setUp(self):
        self.api = SourceHut(Mock(), 'git.sr.ht')
        self.api.raw = Mock()

    def test_tag_dates_preview_notes_and_escaped_links(self):
        self.api.raw.return_value = feed(tag('v2.0-rc1'), tag('release/v1+build', 'Tue, 07 Jul 2026 07:00:00 GMT'))
        stable, preview = self.api.releases(NAME)
        self.api.raw.assert_called_once_with('/~team/project/refs/rss.xml', 'application/rss+xml')
        self.assertEqual(preview['kind'], 'prerelease')
        self.assertEqual(preview['published_at'], '2026-07-07T07:07:05+00:00')
        self.assertEqual((stable['kind'], stable['summary'], stable['downloads']), ('release', 'Notes & fixes', []))
        self.assertEqual(stable['url'], BASE + '/refs/release%2Fv1%2Bbuild')

    def test_stable_identity_and_newest_first_feed_with_tied_dates(self):
        self.api.raw.return_value = feed(tag('v10'), tag('v9'))
        first, latest = self.api.releases(NAME)
        self.assertEqual((first['tag'], latest['tag']), ('v9', 'v10'))
        self.api.raw.return_value = feed(tag('v10'))
        self.assertEqual(self.api.releases(NAME)[0]['release_id'], latest['release_id'])
        self.api.raw.return_value = feed(tag('v10', 'Wed, 08 Jul 2026 08:00:00 -0000'))
        self.assertNotEqual(self.api.releases(NAME)[0]['release_id'], latest['release_id'])

    def test_empty_feed_is_distinct_from_invalid_response(self):
        self.api.raw.return_value = feed()
        self.assertEqual(self.api.releases(NAME), [])
        for data in [b'<html/>', b'<rss/>', b'<rss><channel>', feed('<item/>'),
                     feed(tag('v1'), tag('v1')), feed(tag('../x')), feed(tag('v1', 'invalid')),
                     feed(tag('v1').replace(BASE, 'https://example.org'))]:
            with self.subTest(data=data), self.assertRaises(RemoteError):
                self.api.raw.return_value = data
                self.api.releases(NAME)

    def test_dtd_and_entity_declarations_rejected_independent_of_encoding(self):
        for dtd in ['<!DOCTYPE rss SYSTEM "urn:fixture">',
                    '<!DOCTYPE rss [<!ENTITY note "example">]>']:
            for encoding in ['utf-8', 'utf-16']:
                with self.subTest(encoding=encoding, dtd=dtd), self.assertRaises(RemoteError):
                    self.api.raw.return_value = (dtd + feed().decode()).encode(encoding)
                    self.api.releases(NAME)

    def test_commit_details_anchor_the_log_to_the_requested_tip(self):
        self.api.raw.return_value = feed(commit(NEW, 'Title &amp; changes'), commit(OLD, 'Older'))
        details = self.api.details(NAME, OLD, NEW)
        self.api.raw.assert_called_once_with('/~team/project/log/' + NEW + '/rss.xml', 'application/rss+xml')
        self.assertEqual(details, {'summary':'Title & changes', 'author':'Developer',
                                   'kind':'push', 'commit_count':None})

    def test_unavailable_or_mismatched_details_leave_the_push_intact(self):
        self.api.raw.side_effect = [RemoteError('offline'), b'bad xml', feed(commit(OLD, 'Other commit')),
                                    feed(commit(NEW, 'Wrong repo').replace(BASE, 'https://example.org'))]
        for _ in range(4):
            self.assertEqual(self.api.details(NAME, OLD, NEW),
                             {'summary':'', 'author':'', 'kind':'push', 'commit_count':None})
