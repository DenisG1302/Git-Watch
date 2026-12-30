import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from gitwatch.clients import RemoteError
from gitwatch.service import Watcher
from gitwatch.web import create_app


def version(number, preview=False, **extra):
    return {'id': number, 'tag_name': f'v{number}', 'draft': False, 'prerelease': preview,
            'published_at': f'2026-01-01T00:{number // 60:02}:{number % 60:02}Z', **extra}


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.w = Watcher(data.name)
        self.gh = self.w.github
        self.gh.metadata = Mock(return_value={'full_name': 'owner/project'})
        self.gh.heads = Mock(return_value={'main': 'a' * 40})
        self.gh.details = Mock(return_value={'summary': 'change', 'author': 'dev', 'commit_count': 1})
        self.gh.get = Mock(return_value=[])
        with self.w.store.transaction() as db:
            settings = self.w.store.settings(db)
            settings.update(telegram_token='test', username='owner', chat_id=123)
            self.w.store.save_settings(settings, db)
        self.w._send = Mock()
        self.client = create_app(watcher=self.w).test_client()
        self.headers = {'X-GitWatch': '1', 'Accept-Language': 'en'}

    def add(self, tracking='releases', **extra):
        response = self.client.post('/api/repos', headers=self.headers,
                                    json={'url': 'owner/project', 'tracking': tracking, **extra})
        self.assertEqual(response.status_code, 201)
        self.repo_id = response.json['id']

    def update(self, **changes):
        rev = self.w.store.repo(self.repo_id)['revision']
        response = self.client.patch(f'/api/repos/{self.repo_id}', headers=self.headers,
                                     json={'revision': rev, **changes})
        self.assertEqual(response.status_code, 200)

    def poll(self, *rows):
        self.gh.get.return_value = list(rows)
        self.w.check_repo(self.repo_id)
        return self.w.snapshot()['repos'][0]

    def test_new_monitor_defaults_to_stable_releases_and_edits_keep_selected_mode(self):
        response = self.client.post('/api/repos', headers=self.headers,
                                    json={'url':'owner/project', 'labels':['VPN']})
        self.assertEqual(response.status_code, 201)
        self.repo_id = response.json['id']
        repo = self.poll(version(1), version(2, True))
        self.assertEqual(repo['tracking'], 'releases')
        self.assertFalse(repo['include_prereleases'])
        self.assertEqual(repo['latest_tag'], 'v1')
        self.gh.heads.assert_not_called()
        self.update(tracking='commits')
        self.update(labels=['GTA'])
        self.assertEqual(self.w.store.repo(self.repo_id)['tracking'], 'commits')

    def test_existing_database_migrates_without_changing_monitors_or_queue(self):
        with tempfile.TemporaryDirectory() as old:
            with closing(sqlite3.connect(Path(old)/'gitwatch.sqlite3')) as db:
                db.executescript("""
                    CREATE TABLE repos(id INTEGER PRIMARY KEY, full_name TEXT, heads TEXT, initialized INTEGER,
                                       enabled INTEGER, interval_minutes INTEGER);
                    CREATE TABLE events(id INTEGER PRIMARY KEY, delivery TEXT, next_attempt REAL, created REAL);
                    INSERT INTO repos VALUES(7,'owner/project','{}',1,0,45);
                    INSERT INTO events VALUES(3,'pending',0,1);
                """)
            for _ in range(2):
                snapshot = Watcher(old).snapshot()
                repo = snapshot['repos'][0]
                self.assertEqual((repo['tracking'], repo['initialized'], repo['enabled'], repo['interval_minutes']),
                                 ('commits', True, False, 45))
                self.assertEqual(repo['display_name'], '')
                self.assertEqual(snapshot['events'][0]['display_name'], '')
                self.assertEqual(snapshot['events'][0]['downloads'], [])
                self.assertEqual(snapshot['stats']['pending'], 1)

    def test_baseline_drafts_multiple_versions_out_of_order_and_restart(self):
        self.add()
        self.assertEqual(self.poll(version(5), {'draft': True})['latest_tag'], 'v5')
        self.assertEqual(self.w.store.events(), [])
        backdated = version(1, published_at='2026-01-02T00:00:00Z')
        repo = self.poll(backdated, version(6), version(5, body='edited'))
        self.assertEqual(repo['latest_tag'], 'v1')
        self.assertTrue(repo['initialized'])
        self.assertEqual([e['tag'] for e in self.w.store.events()], ['v1', 'v6'])
        self.w = Watcher(self.w.store.directory)
        self.w.github = self.gh
        self.poll()
        self.poll(version(5), version(6), backdated)
        self.assertEqual(len(self.w.store.events()), 2)
        self.gh.heads.assert_not_called()
        self.gh.details.assert_not_called()

    def test_tracking_name_is_optional_editable_and_preserved_in_event_history(self):
        self.add(display_name='  Ядро & <test>  ')
        repo = self.poll(version(1))
        self.assertEqual((repo['display_name'], repo['full_name']), ('Ядро & <test>', 'owner/project'))
        self.update(interval_minutes=15)
        self.poll(version(2), version(1))
        self.update(display_name='New name')
        self.poll(version(3), version(2), version(1))
        self.w.deliver_once()
        self.assertIn('Ядро &amp; &lt;test&gt; (owner/project)', self.w._send.call_args.args[1])
        self.update(display_name='  ')
        self.assertEqual(self.client.get('/api/state').json['repos'][0]['display_name'], '')
        self.w.remove_repo(self.repo_id)
        events = self.client.get('/api/state').json['events']
        self.assertEqual([(e['tag'], e['display_name'], e['repo_id']) for e in events],
                         [('v3', 'New name', None), ('v2', 'Ядро & <test>', None)])

    def test_blank_label_uses_project_name_from_github_in_notifications(self):
        self.gh.metadata.return_value = {'full_name': 'owner/ProjectName'}
        self.add(display_name='  ')
        self.poll(version(1))
        self.poll(version(2), version(1))
        self.w.deliver_once()
        self.assertEqual(self.w._send.call_args.args[1].splitlines()[1], 'ProjectName')
        self.assertEqual(self.w.store.repo(self.repo_id)['display_name'], '')

    def test_renaming_keeps_schedule_branches_and_release_baseline(self):
        self.add(tracking='both', mode='branch', branch='main')
        before = self.poll(version(1))
        self.update(display_name='App', tracking='both', mode='branch', branch='main',
                    interval_minutes=5, include_prereleases=False)
        after = self.w.snapshot()['repos'][0]
        self.assertEqual(after, {**before, 'display_name':'App', 'revision':before['revision'] + 1})
        self.poll(version(1))
        self.assertEqual(self.w.store.events(), [])

    def test_invalid_tracking_names_rejected_without_writing_or_fetching(self):
        for invalid in [None, 42, False, [], 'x'*81, 'a\nb', 'a\x00b', 'a\ud800b']:
            with self.subTest(invalid=invalid):
                response = self.client.post('/api/repos', headers=self.headers,
                                            json={'url':'owner/project','display_name':invalid})
                self.assertEqual(response.status_code, 400)
                self.assertIn('tracking name', response.json['error'])
        self.gh.metadata.assert_not_called()
        self.add(display_name='я'*80)
        response = self.client.patch(f'/api/repos/{self.repo_id}', headers={'X-GitWatch':'1','Accept-Language':'ru'},
                                     json={'display_name':'я'*81,'revision':0})
        self.assertEqual(response.status_code, 400)
        self.assertIn('Имя отслеживания', response.json['error'])
        self.assertEqual(self.w.store.repo(self.repo_id)['display_name'], 'я'*80)

    def test_empty_baseline_previews_then_promotion_to_stable(self):
        self.add()
        self.assertTrue(self.poll()['initialized'])
        self.poll(version(1, True))
        self.update(include_prereleases=True)
        self.poll(version(1, True))
        self.assertEqual(self.w.store.events(), [])
        self.poll(version(2, True), version(1))
        self.poll(version(2), version(1))
        self.assertEqual([(e['tag'],e['kind']) for e in self.w.store.events()],
                         [('v2','release'), ('v2','prerelease'), ('v1','release')])
        self.update(include_prereleases=False)
        self.assertEqual([e['delivery'] for e in self.w.store.events()], ['pending','skipped','pending'])

    def test_combined_tracking_preserves_independent_baselines_and_respects_mode_change(self):
        self.add('commits', interval_minutes=17, mode='default')
        self.poll()
        self.gh.get.assert_not_called()
        self.update(tracking='both')
        self.gh.heads.return_value = {'main': 'b'*40}
        self.poll(version(1))
        self.assertEqual([e['kind'] for e in self.w.store.events()], ['push'])
        self.update(tracking='releases')
        self.gh.heads.reset_mock()
        self.poll(version(2), version(1))
        self.gh.heads.assert_not_called()
        self.assertEqual([e['delivery'] for e in self.w.store.events()], ['pending', 'skipped'])
        self.update(tracking='both')
        repo = self.poll(version(3), version(2), version(1))
        self.assertEqual((repo['interval_minutes'],repo['mode']), (17, 'default'))
        self.assertEqual([e['kind'] for e in self.w.store.events()], ['release', 'release', 'push'])
        self.update(tracking='commits')
        self.w.deliver_once()
        self.w._send.assert_not_called()

    def test_partial_failure_does_not_consume_unseen_release_or_block_branches(self):
        self.add('both')
        self.poll(version(1))
        self.gh.heads.return_value = {'main': 'c'*40}
        repo = self.poll(version(2), {'unexpected': 'response'})
        self.assertTrue(repo['last_error'])
        self.assertEqual(repo['latest_tag'], 'v1')
        self.assertEqual(self.w.store.events()[0]['kind'], 'push')
        self.gh.heads.side_effect = RemoteError('offline', time.time()+3600)
        repo = self.poll(version(2), version(1))
        self.assertGreater(repo['next_check'], time.time()+3500)
        self.assertEqual(self.w.store.events()[0]['tag'], 'v2')

    def test_pagination_failure_does_not_record_partial_baseline(self):
        self.add()
        first = [version(i) for i in range(2, 102)]
        self.gh.get.side_effect = [first, RemoteError('offline'), first, [version(1)]]
        self.assertFalse(self.poll()['initialized'])
        self.assertTrue(self.poll()['initialized'])
        self.assertIn('page=2', self.gh.get.call_args.args[0])
        self.assertFalse(self.w.store.events())
        self.gh.get.side_effect = None
        self.poll(version(1))
        self.assertFalse(self.w.store.events())

    def test_telegram_notification_and_download_links_are_escaped(self):
        self.add()
        self.poll()
        url = 'https://github.com/owner/project/releases/download/v1/app.zip'
        assets = [{'name':'wrong', 'browser_download_url':'https://example.org/bad'},
                  {'name':'app & <x>.zip', 'browser_download_url':url}]
        self.poll(version(1, tag_name='test/1', name='A <B>', body='Fix & update\n' + 'x'*6000, assets=assets))
        event = self.client.get('/api/state').json['events'][0]
        self.assertEqual(len(event['downloads']), 1)
        self.assertEqual(event['url'], 'https://github.com/owner/project/releases/tag/test%2F1')
        self.w.deliver_once()
        text = self.w._send.call_args.args[1]
        self.assertIn('Новый релиз', text)
        self.assertIn('test/1', text)
        self.assertIn('A &lt;B&gt;', text)
        self.assertIn('Fix &amp; update', text)
        self.assertIn(url, text)
        self.assertNotIn('wrong', text)
        self.assertNotIn('Ветка:', text)
        self.assertLess(len(text), 4096)
        self.assertEqual(self.w.store.events()[0]['delivery'], 'sent')

    def test_invalid_options_and_stale_check(self):
        for invalid in ({'tracking':'tags'}, {'include_prereleases':1}):
            response = self.client.post('/api/repos', json={'url':'owner/project', **invalid}, headers=self.headers)
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.json['error'].startswith('Choose'))
        self.add()
        self.poll()
        def reconfigure(_):
            self.update(tracking='commits')
            return [version(1)]
        self.gh.get.side_effect = reconfigure
        self.poll()
        self.assertFalse(self.w.store.events())
        self.assertFalse(self.w.store.repo(self.repo_id)['releases_initialized'])

    def test_telegram_setup_offers_releases_and_combined_tracking(self):
        self.gh.metadata.side_effect = lambda name: {'full_name': name}
        for i, text in enumerate(['/add owner/project', 'Только релизы', 'Только стабильные', '15 мин',
                                  '/add other/repo', 'Коммиты и релизы', 'Включить предварительные',
                                  'Основная ветка', '5 мин']):
            self.w.process_update({'update_id':i, 'message':{'date':time.time(),'text':text,
                'from':{'id':123,'username':'owner'}, 'chat':{'id':123,'type':'private'}}},self.w.store.settings())
        self.assertEqual([(r['tracking'],r['include_prereleases'],r['mode']) for r in self.w.snapshot()['repos']],
                         [('both',True,'default'),('releases',False,'all')])
        self.gh.heads.assert_not_called()
