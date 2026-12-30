import json
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from gitwatch.clients import InputError, RemoteError, event_text, parse_repo
from gitwatch.service import Watcher
from gitwatch.web import create_app


NAME = 'git.gtahub.st/team/project'
URL = 'https://' + NAME
PATH = '/repos/team/project'
META = {'full_name':'team/project', 'default_branch':'main'}
OLD, NEW = 'a' * 40, 'b' * 40


def branch(name, sha):
    return {'name':name, 'commit':{'id':sha}}


def release(number, preview=False, **extra):
    return {'id':number, 'tag_name':f'v{number}', 'draft':False, 'prerelease':preview,
            'published_at':f'2026-01-01T00:00:{number:02}Z', **extra}


class GtaHubTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.w = Watcher(data.name)
        self.w.github = Mock()
        self.w.github.metadata.return_value = META
        self.w.github.heads.return_value = {'main':OLD}
        self.w._send = Mock()
        self.api = self.w.gtahub
        self.client = create_app(watcher=self.w).test_client()
        self.headers = {'X-GitWatch':'1', 'Accept-Language':'en'}
        with self.w.store.transaction() as db:
            settings = self.w.store.settings(db)
            settings.update(github_token='test-only', telegram_token='dummy', username='owner', chat_id=123)
            self.w.store.save_settings(settings, db)

    def test_links_and_hostname_boundaries(self):
        for url in [NAME, URL+'/', URL+'.git/', URL+'/releases', 'https://GIT.GTAHUB.ST/team/project']:
            self.assertEqual(parse_repo(url), NAME)
        self.assertEqual(parse_repo('git.gtahub.st/test_1/github--Foo.Bar'), 'git.gtahub.st/test_1/github--Foo.Bar')
        self.assertEqual(parse_repo('team/project'), 'team/project')
        self.assertEqual(parse_repo('https://github.com/team/project/releases'), 'team/project')
        for bad in ['http://'+NAME, URL+'?param=a', URL+'#section', URL+'/tree/main',
                    'git.gtahub.st/team/..', 'git.gtahub.st/./test', 'git.gtahub.st/team/.git',
                    'git.gtahub.st.example/team/project', 'https://git.gtahub.st@github.com/team/project',
                    'https://user@git.gtahub.st/team/project', 'https://git.gtahub.st:443/team/project',
                    'https://git.gtahub.st//team/project', 'https://git.gtahub.st/team%2Fproject',
                    'https://github.com/git.gtahub.st/team/project', 'git.gtahub.st/team/pro\nject']:
            with self.subTest(bad=bad), self.assertRaises(InputError):
                parse_repo(bad)

    def test_public_api_isolated_from_github_credentials_and_redirects(self):
        with patch('gitwatch.clients.requests.Session') as factory:
            session = factory.return_value.__enter__.return_value
            response = session.get.return_value
            response.status_code = 200
            response.json.return_value = META
            with patch.object(self.w.store, 'settings', side_effect=AssertionError):
                self.assertEqual(self.api.metadata(NAME), META)
            self.assertIs(session.trust_env, False)
            args, kwargs = session.get.call_args
            self.assertEqual(args, ('https://git.gtahub.st/api/v1'+PATH,))
            self.assertNotIn('Authorization', kwargs['headers'])
            self.assertNotIn('auth', kwargs)
            self.assertIs(kwargs['allow_redirects'], False)
            response.status_code = 302
            response.headers = {'Location':'https://example.org'}
            with self.assertRaises(RemoteError):
                self.api.metadata(NAME)
            self.assertEqual(session.get.call_count, 2)
            response.status_code = 404
            res = self.client.post('/api/repos', headers=self.headers, json={'url':URL})
            self.assertEqual(res.status_code, 502)
            self.assertIn('GTA HUB', res.json['error'])
            self.assertTrue(res.json['error'].isascii())
        self.assertFalse(self.w.github.mock_calls)

    def test_same_project_on_two_hosts_is_independent_and_survives_restart(self):
        self.api.get = Mock(return_value=META)
        self.w.add_repo({'url':'team/project'})
        res = self.client.post('/api/repos', headers=self.headers, json={'url':URL+'.git', 'tracking':'releases'})
        self.assertEqual(res.status_code, 201)
        with self.assertRaises(InputError):
            self.w.add_repo({'url':URL.upper()})
        self.assertEqual(self.api.get.call_count, 1)
        w = Watcher(self.w.store.directory)
        self.assertEqual([(r['full_name'], r['url']) for r in w.store.repos()],
                         [(NAME, URL), ('team/project','https://github.com/team/project')])
        w.gtahub.get = Mock(return_value=[release(1)])
        w.check_repo(res.json['id'])
        self.assertEqual(w.store.repos()[0]['latest_tag'], 'v1')
        self.assertFalse(w.store.repos()[1]['latest_tag'])
        w.gtahub.get.assert_called_once_with(PATH+'/releases?limit=50&page=1')

    def test_metadata_cannot_switch_providers(self):
        self.api.get = Mock(return_value={'full_name':'github.com/team/project'})
        with self.assertRaises(InputError):
            self.w.add_repo({'url':URL})
        self.w.github.metadata.return_value = {'full_name':NAME}
        with self.assertRaises(InputError):
            self.w.add_repo({'url':'team/project'})
        self.assertFalse(self.w.store.repos())

    def test_web_branch_choices_pagination_and_default(self):
        first = [branch(f'feature/{i}', OLD) for i in range(50)]
        self.api.get = Mock(side_effect=[META, first, [branch('main', NEW)], META, branch('main', NEW)])
        res = self.client.post('/api/repos/branches', headers=self.headers, json={'url':NAME+'/releases'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json['full_name'], NAME)
        self.assertEqual(len(res.json['branches']), 51)
        self.assertEqual(res.json['branches'][0], 'main')
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'default'}), {'main':NEW})
        self.assertEqual([call.args[0] for call in self.api.get.call_args_list],
                         [PATH, PATH+'/branches?limit=50&page=1', PATH+'/branches?limit=50&page=2',
                          PATH, PATH+'/branches/main'])
        self.assertFalse(self.w.github.mock_calls)

    def test_bot_uses_correct_host_for_pasted_link_and_specific_branch(self):
        entry = branch('feature/sub', OLD)
        self.api.get = Mock(side_effect=[META,META,[entry],entry,META,entry])
        for i, text in enumerate([URL, 'Только коммиты', 'Выбрать ветку', '⑂ feature/sub', '5 мин']):
            msg = {'date':time.time(), 'text':text, 'from':{'id':123,'username':'owner'},
                   'chat':{'id':123,'type':'private'}}
            self.w.process_update({'update_id':i,'message':msg}, self.w.store.settings())
        repo = self.w.store.repos()[0]
        self.assertEqual((repo['url'],repo['branch']), (URL,'feature/sub'))
        self.api.get.assert_called_with(PATH+'/branches/feature%2Fsub')
        self.assertFalse(self.w.github.mock_calls)

    def test_branch_events_use_forgejo_commit_endpoint_and_do_not_delete_on_error(self):
        self.api.get = Mock(side_effect=[META,[branch('main',OLD)], [{'name':'main','commit':{}}],
            [branch('main',NEW)], {'commit':{'message':'Update\nbody','author':{'name':'Dev'}}},
            {'total_commits':3}, []])
        rid = self.w.add_repo({'url':URL, 'tracking':'commits'})['id']
        for _ in range(2):
            self.w.check_repo(rid)
        self.assertTrue(self.w.store.repo(rid)['last_error'])
        self.assertFalse(self.w.store.events())
        self.w.check_repo(rid)
        event = self.w.store.events()[0]
        self.assertEqual((event['kind'],event['summary'],event['author'],event['commit_count']),
                         ('push','Update','Dev',3))
        self.assertIn(PATH+'/git/commits/'+NEW, [call.args[0] for call in self.api.get.call_args_list])
        self.assertEqual(event['url'], URL+'/compare/'+OLD+'...'+NEW)
        self.assertIn('GTA HUB', event_text(event))
        self.w.check_repo(rid)
        self.assertEqual(self.w.store.events()[0]['url'], URL+'/branches')

    def test_releases_downloads_and_installed_mark(self):
        asset = URL+'/releases/download/v2/tool.zip'
        urls = [asset, URL+'/releases/download/%2e%2e/test.zip', 'https://github.com/team/project/releases/download/v2/tool.zip',
                URL+'-other/releases/download/v2/tool.zip', 'https://example.org/file.zip']
        latest = release(2, assets=[{'name':'Tool','browser_download_url':u} for u in urls])
        self.api.get = Mock(side_effect=[META,[release(1)], [release(3,True),latest,release(1),{'draft':True}]])
        rid = self.w.add_repo({'url':URL,'tracking':'releases'})['id']
        self.w.check_repo(rid)
        self.assertFalse(self.w.store.events())
        self.w.set_installed(rid,self.w.store.repo(rid)['release_key'],True)
        self.w.check_repo(rid)
        repo = self.w.snapshot()['repos'][0]
        self.assertEqual((repo['installed_tag'],repo['latest_tag'],repo['installed']), ('v1','v2',False))
        event, = self.w.store.events()
        self.assertEqual(event['url'], URL+'/releases/tag/v2')
        self.assertEqual(json.loads(event['downloads']), [{'name':'Tool', 'url':asset}])
        self.w.deliver_once()
        self.assertIn('GTA HUB', self.w._send.call_args.args[1])
        self.assertNotIn('GitHub', self.w._send.call_args.args[1])
        self.assertTrue(self.w._send.call_args.kwargs['inline'])
        self.assertFalse(self.w.github.mock_calls)

    def test_an_inflight_check_cannot_set_the_baseline_of_a_replacement_host(self):
        rid = self.w.add_repo({'url':'team/project', 'tracking':'releases'})
        self.api.metadata = Mock(return_value=META)

        def replace_host(name):
            self.w.remove_repo(rid['id'])
            self.assertEqual(self.w.add_repo({'url':URL, 'tracking':'releases'}), rid)
            return [{'release_id':1, 'kind':'release', 'tag':'github-only'}]

        self.w.github.releases.side_effect = replace_host
        self.w.check_repo(rid['id'])
        current = self.w.store.repo(rid['id'])
        self.assertEqual(current['full_name'], NAME)
        self.assertFalse(current['latest_tag'])
        self.assertFalse(current['releases_initialized'])

    def test_rate_limits_are_separate_and_manual_checks_obey_them(self):
        self.w.store.put_meta('github', {'retry_at':time.time()+300})
        self.api.metadata = Mock(return_value=META)
        gh = self.w.add_repo({'url':'team/project', 'tracking':'commits'})['id']
        gta = self.w.add_repo({'url':URL, 'tracking':'commits'})['id']
        self.w.request_check()
        with patch('gitwatch.clients.requests.Session') as factory:
            get = factory.return_value.__enter__.return_value.get
            get.return_value.status_code = 429
            get.return_value.headers = {'Retry-After':'90'}
            self.w.poll_once()
            self.assertGreater(self.w.store.meta('gtahub')['retry_at'], time.time()+85)
            self.assertTrue(self.w.store.repo(gta)['last_error'])
            self.assertIsNone(self.w.store.repo(gh)['last_checked'])
            self.w.request_check()
            self.w.poll_once()
            self.assertGreater(self.w.store.meta('github')['retry_at'], time.time()+280)
            self.w.store.put_meta('github', {})
            self.w.poll_once()
            self.w.github.heads.assert_called_once()
            get.assert_called_once()
