import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gitwatch.clients import Gitee, RemoteError
from gitwatch.gitrefs import GitRefs
from gitwatch.gitverse import GitVerse
from gitwatch.hosts import (GITHUB, HOSTS, InputError, change_url, parse_repo, qualified_name,
                            rate_key, repo_host, repo_path, repo_url, uses_tags, version_url)
from gitwatch.service import Watcher


OLD, NEW = 'a' * 40, 'b' * 40
GITVERSE = 'gitverse.ru/team/project'
GITEE = 'gitee.com/team/project'
HEADER = b'001e# service=git-upload-pack\n0000'


def packet(line):
    payload = (line + '\n').encode()
    return f'{len(payload) + 4:04x}'.encode() + payload


def advertisement(sha=OLD):
    return (HEADER + packet(sha + ' HEAD\0multi_ack symref=HEAD:refs/heads/main side-band')
            + packet(sha + ' refs/heads/main') + packet(NEW + ' refs/heads/feature/тест')
            + packet(OLD + ' refs/tags/v1') + b'0000')


def gitverse_page(project='team/project', **fields):
    info = {'full_name':project, 'owner':{'avatar_url':'https://gitverse.ru/avatars/team'}}
    stream = '1:' + json.dumps({'repoInfo':info, **fields}, separators=(',', ':'), ensure_ascii=False)
    split = len(stream) // 2
    return ''.join('<script nonce="fixture">self.__next_f.push(' + json.dumps([1, chunk]) + ')</script>'
                   for chunk in [stream[:split], stream[split:]]).encode()


def gitverse_release(number, **changes):
    return {'id':number, 'tagName':f'v{number}', 'isDraft':False, 'isPrerelease':False,
            'createdAt':f'2026-03-0{number}T12:00:00Z', **changes}


class HostTests(unittest.TestCase):
    def test_supported_origins_and_provider_paths(self):
        examples = {
            'team/project':'team/project',
            'https://GITHUB.COM/team/project.git/':'team/project',
            'https://GITLAB.COM/group/sub/team/project/-/releases':'gitlab.com/group/sub/team/project',
            'invent.kde.org/group/sub/project.git':'invent.kde.org/group/sub/project',
            'gitflic.ru/project/team/project/release':'gitflic.ru/project/team/project',
            'https://git.sr.ht/~team/project/refs':'git.sr.ht/~team/project',
            'bitbucket.org/team/project/src/':'bitbucket.org/team/project',
            'https://gitverse.ru/team/project/releases':GITVERSE,
            'gitee.com/team/project.git':GITEE,
            'https://codeberg.org/team/releases':'codeberg.org/team/releases',
        }
        for value, expected in examples.items():
            with self.subTest(value=value):
                self.assertEqual(parse_repo(value), expected)
                self.assertEqual(parse_repo(repo_url(expected)), expected)
                self.assertEqual(qualified_name(repo_path(expected), repo_host(expected)), expected)
        self.assertEqual(repo_path('gitflic.ru/project/team/project'), 'team/project')
        self.assertTrue(uses_tags('git.sr.ht/~team/project'))
        self.assertTrue(uses_tags('bitbucket.org/team/project'))
        self.assertFalse(uses_tags(GITVERSE))

    def test_rejects_spoofing_path_traversal_and_unsupported_nesting(self):
        for value in ['https://gitlab.com.example.org/team/project', 'https://gitlab.com@evil.org/team/project',
                      'https://user@gitlab.com/team/project', 'https://gitlab.com:443/team/project',
                      'http://gitlab.com/team/project', 'https://127.0.0.1/team/project',
                      'gitlab.com/team/../project', 'gitlab.com/team//project', 'gitlab.com/team/project/-/tree/main',
                      'gitlab.com/team/project?token=a', 'gitlab.com/team/project#title',
                      'gitlab.com/team%2Fgroup/project', 'bitbucket.org/team/sub/project',
                      'gitverse.ru/team/sub/project', 'gitflic.ru/team/project', 'git.sr.ht/team/project',
                      'git.sr.ht/~../project', 'https://github.com/gitee.com/team/project']:
            with self.subTest(value=value), self.assertRaises(InputError):
                parse_repo(value)
        with self.assertRaises(InputError):
            qualified_name('github.com/team/project', 'gitee.com')

    def test_provider_specific_compare_commit_branch_and_version_links(self):
        compare = f'/compare/{OLD}...{NEW}'
        commit = '/commit/' + NEW
        tag = 'v1%2Fbuild%2B1'
        uuid = '11223344-5566-7788-9900-aabbccddeeff'
        for name, pushed, created, deleted, release in [
            ('team/project', compare, commit, '/branches', '/releases/tag/' + tag),
            ('codeberg.org/team/project', compare, commit, '/branches', '/releases/tag/' + tag),
            ('gitlab.com/group/team/project', '/-' + compare, '/-' + commit, '/-/branches', '/-/releases/' + tag),
            ('bitbucket.org/team/project', f'/branches/compare/{NEW}..{OLD}', '/commits/' + NEW,
             '/branches', '/commits/tag/' + tag),
            ('git.sr.ht/~team/project', commit, commit, '/refs', '/refs/' + tag),
            ('gitflic.ru/project/team/project', commit, commit, '/branch', '/release/' + uuid),
            (GITEE, commit, commit, '/branches', '/releases/tag/' + tag),
            (GITVERSE, commit, commit, '/branches', '/releases/tag/' + tag),
        ]:
            with self.subTest(name=name):
                base = repo_url(name)
                repo = {'full_name':name, 'url':base, 'latest_tag':'v1/build+1', 'latest_release':'release:' + uuid}
                self.assertEqual(change_url(repo, OLD, NEW), base + pushed)
                self.assertEqual(change_url(repo, '', NEW), base + created)
                self.assertEqual(change_url(repo, OLD, ''), base + deleted)
                self.assertEqual(version_url(repo), base + release)


class GitRefsTests(unittest.TestCase):
    def test_advertisement_default_branch_unicode_byte_lengths_and_ignored_tags(self):
        for name, path in [(GITVERSE, '/team/project.git'), ('git.sr.ht/~team/project', '/~team/project')]:
            with self.subTest(name=name):
                api = GitRefs(Mock(), repo_host(name))
                api.raw = Mock(return_value=advertisement())
                self.assertEqual(api.metadata(name)['default_branch'], 'main')
                self.assertEqual(api.raw.call_args.args[0], path + '/info/refs?service=git-upload-pack')
                self.assertEqual(api.heads({'full_name':name, 'mode':'all'}), {'main':OLD, 'feature/тест':NEW})
                self.assertEqual(api.heads({'full_name':name, 'mode':'default'}), {'main':OLD})
                self.assertEqual(api.check_branch(name, 'feature/тест'), NEW)
                self.assertEqual(api.heads({'full_name':name, 'mode':'branch', 'branch':'gone'}), {})
                with self.assertRaises(RemoteError) as error:
                    api.check_branch(name, 'gone')
                self.assertEqual(error.exception.status, 404)

    def test_only_complete_advertisements_can_replace_heads(self):
        api = GitRefs(Mock(), 'gitverse.ru')
        api.raw = Mock(return_value=HEADER + b'0000')
        repo = {'full_name':GITVERSE, 'mode':'all'}
        self.assertEqual(api.heads(repo), {})
        valid = advertisement()
        for data in [b'', HEADER, valid[:-4], valid[:-1], valid + b'x', HEADER + b'0020bad',
                     HEADER + b'zzzz', HEADER + b' 000', HEADER + b'+000', HEADER + b'0005\xff0000',
                     valid[:-4] + packet(NEW + ' refs/heads/main') + b'0000']:
            with self.subTest(data=data), self.assertRaises(RemoteError):
                api.raw.return_value = data
                api.heads(repo)


class GitVerseTests(unittest.TestCase):
    def setUp(self):
        self.api = GitVerse(Mock(), 'gitverse.ru')
        self.api.raw = Mock()

    def test_split_json_pagination_drafts_visibility_and_release_links(self):
        first = [gitverse_release(4, isDraft=True), gitverse_release(3, isAuthorizedOnly=True)]
        second = [gitverse_release(2, tagName='v2/rc1', isPrerelease=True, content='$2f'),
                  gitverse_release(1, title='Релиз', content='Notes')]
        self.api.raw.side_effect = [gitverse_page(releasesList={'data':rows,'total':4}) for rows in [first, second]]
        stable, preview = self.api.releases(GITVERSE)
        self.assertEqual((stable['release_id'], stable['summary']), (1, 'Релиз\nNotes'))
        self.assertEqual((preview['kind'], preview['summary']), ('prerelease', ''))
        self.assertEqual(preview['url'], 'https://' + GITVERSE + '/releases/tag/v2%2Frc1')
        self.assertEqual([c.args[0] for c in self.api.raw.call_args_list],
                         ['/team/project/releases?page=1', '/team/project/releases?page=2'])

    def test_rejects_unrelated_or_incomplete_pages(self):
        partial = gitverse_page(releasesList={'total':2, 'data':[gitverse_release(1)]})
        empty = gitverse_page(releasesList={'total':2, 'data':[]})
        wrong = gitverse_page('other/project', releasesList={'total':0, 'data':[]})
        for pages in [[wrong], [b'<html/>'], [partial, empty], [partial, partial],
                      [gitverse_page(releasesList={'total':1, 'data':[gitverse_release(1, tagName='../v1')]})]]:
            with self.subTest(pages=pages), self.assertRaises(RemoteError):
                self.api.raw.side_effect = pages
                self.api.releases(GITVERSE)

    def test_only_exact_commit_matches_supply_summary_and_author(self):
        row = {'sha':NEW, 'commit':{'message':'Subject\nBody', 'author':{'name':'Developer'}}}
        self.api.raw.return_value = gitverse_page(commits={'data':[row]})
        self.assertEqual(self.api.avatar_url(GITVERSE), 'https://gitverse.ru/avatars/team')
        result = self.api.details(GITVERSE, OLD, NEW)
        self.assertEqual((result['author'], result['summary']), ('Developer', 'Subject'))
        self.assertFalse(self.api.details(GITVERSE, NEW, OLD)['summary'])


class PublicHostIntegrationTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(lambda: self.assertFalse(Path(data.name).exists()))
        self.addCleanup(data.cleanup)
        self.w = Watcher(data.name)
        sessions = patch('gitwatch.clients.requests.Session')
        self.addCleanup(sessions.stop)
        self.session = sessions.start().return_value.__enter__.return_value
        self.response = self.session.get.return_value
        self.response.status_code = 200
        self.response.headers = {}
        self.response.json.return_value = {'full_name':'team/project'}
        self.w.github.get = Mock(side_effect=AssertionError('Unexpected GitHub request'))

    def test_all_public_adapters_ignore_github_credentials_and_redirects(self):
        with patch.object(self.w.store, 'settings', return_value={'github_token':'test-only'}) as settings:
            for host in HOSTS.keys() - {GITHUB}:
                with self.subTest(host=host):
                    name = qualified_name('~team/project' if host == 'git.sr.ht' else 'team/project', host)
                    api = self.w.source(name)
                    self.assertIsNot(api, self.w.github)
                    api.get('/fixture')
                    args, kwargs = self.session.get.call_args
                    origin = 'api.bitbucket.org' if host == 'bitbucket.org' else host
                    self.assertTrue(args[0].startswith('https://' + origin + '/'))
                    self.assertIs(self.session.trust_env, False)
                    self.assertIs(kwargs['allow_redirects'], False)
                    self.assertNotIn('Authorization', kwargs['headers'])
                    self.assertNotIn('auth', kwargs)
                    self.assertNotIn('test-only', repr(self.session.get.call_args))
            settings.assert_not_called()
        self.response.status_code = 302
        self.response.headers = {'Location':'https://github.com/team/project'}
        with self.assertRaises(RemoteError):
            self.w.source(GITEE).get('/fixture')
        self.w.github.get.assert_not_called()

    def test_rate_limit_blocks_only_the_origin_even_for_the_same_adapter(self):
        blocked = self.w.add_repo({'url':'codeberg.org/team/project', 'tracking':'commits'})['id']
        other = self.w.add_repo({'url':'gitea.com/team/project', 'tracking':'commits'})['id']
        self.response.status_code = 429
        self.response.headers = {'Retry-After':'120'}
        self.w.check_repo(blocked)
        until = self.w.store.meta(rate_key('codeberg.org'))['retry_at']
        self.assertGreater(until, time.time() + 110)
        self.assertEqual(self.w.snapshot()['cooldowns'], {'codeberg.org':until})
        self.response.status_code = 200
        self.response.json.return_value = []
        self.session.get.reset_mock()
        self.w.request_check()
        self.w.poll_once()
        self.w.poll_once()
        self.assertTrue(self.w.store.repo(other)['initialized'])
        self.assertFalse(self.w.store.repo(blocked)['initialized'])
        self.session.get.assert_called_once()
        self.assertTrue(self.session.get.call_args.args[0].startswith('https://gitea.com/api/v1/'))

    def test_disabled_forgejo_releases_keep_commit_monitor_active(self):
        name = 'projects.blender.org/team/project'
        self.session.get.return_value.status_code = 403
        client = self.w.source(name)
        with patch.object(client, 'metadata', return_value={'full_name':'team/project'}):
            rid = self.w.add_repo({'url':name, 'tracking':'both'})['id']
        with patch.object(client, 'heads', return_value={'main':OLD}):
            self.w.check_repo(rid)
        r = self.w.snapshot()['repos'][0]
        self.assertIn('Нет доступа к релизам', r['last_error'])
        self.assertEqual(r['heads'], {'main':OLD})
        self.assertFalse(r['releases_initialized'])

    def test_gitee_uses_v5_and_created_at_without_a_draft_field(self):
        self.assertIsInstance(self.w.source(GITEE), Gitee)
        rid = self.w.add_repo({'url':GITEE,'tracking':'both'})['id']
        row = {'id':1, 'created_at':'2026-02-01T00:00:00Z', 'prerelease':False, 'tag_name':'v1'}
        branch = {'name':'main', 'commit':{'sha':OLD}}
        self.response.json.side_effect = [[row], [branch], [dict(row, id=2, tag_name='v2'), row], [branch]]
        self.w.check_repo(rid)
        self.assertFalse(self.w.store.events())
        self.w.check_repo(rid)
        event, = self.w.store.events()
        self.assertEqual(event['url'], 'https://' + GITEE + '/releases/tag/v2')
        self.assertEqual(self.w.snapshot()['repos'][0]['latest_url'], event['url'])
        self.assertEqual(json.loads(self.w.store.repo(rid)['heads']), {'main':OLD})
        self.assertEqual(self.session.get.call_args_list[0].args[0], 'https://gitee.com/api/v5/repos/team/project')

    def test_gitee_ignores_drafts_and_rejects_unsafe_tags(self):
        row = {'id':1, 'created_at':'2026-02-01T00:00:00Z', 'prerelease':False}
        self.response.json.return_value = [dict(row, draft=True, tag_name='draft')]
        self.assertEqual(self.w.source(GITEE).releases(GITEE), [])
        self.response.json.return_value = [dict(row, tag_name='../project')]
        with self.assertRaises(RemoteError):
            self.w.source(GITEE).releases(GITEE)

    def test_incomplete_gitverse_advertisement_does_not_announce_branch_deletions(self):
        self.response.content = advertisement()
        rid = self.w.add_repo({'url':GITVERSE, 'tracking':'commits'})['id']
        self.w.check_repo(rid)
        heads = self.w.store.repo(rid)['heads']
        self.assertEqual(json.loads(heads), {'main':OLD, 'feature/тест':NEW})
        self.response.content = advertisement(NEW)[:-4]
        self.w.check_repo(rid)
        self.assertTrue(self.w.store.repo(rid)['last_error'])
        self.assertEqual(self.w.store.repo(rid)['heads'], heads)
        self.assertFalse(self.w.store.events())
        self.response.content = advertisement(NEW)
        self.w.check_repo(rid)
        event, = self.w.store.events()
        self.assertEqual((event['kind'], event['branch'], event['sha']), ('push', 'main', NEW))
