import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from gitwatch.hosts import InputError
from gitwatch.labels import validate_labels
from gitwatch.service import Watcher
from gitwatch.web import create_app


class LabelValidationTests(unittest.TestCase):
    def test_normalization_keeps_first_spelling_and_order(self):
        labels = ['  #ВПН ', 'впн', 'ГТА', '  Е\u0308ж  дома ', 'ЁЖ дома', '👩‍💻', 'C#', 'VPN']
        self.assertEqual(validate_labels(labels), ['ВПН', 'ГТА', 'Ёж дома', '👩‍💻', 'C#', 'VPN'])
        self.assertEqual(validate_labels([]), [])
        self.assertEqual(validate_labels(['🎮' * 32]), ['🎮' * 32])
        ten = [str(n) for n in range(10)]
        self.assertEqual(validate_labels(ten + ten), ten)

    def test_invalid_inputs(self):
        for value in [None, 'VPN', {}, [None], [1], [True], [''], ['  '], ['#'], ['##'],
                      ['a,b'], ['a\nb'], ['x\r'], ['a\tb'], ['a\x00'], ['\u200b'], ['\u202e'],
                      ['a\u2028b'], ['a\u2029b'], ['\ud800'], ['🎮' * 33], [str(n) for n in range(11)]]:
            with self.subTest(value=value), self.assertRaises(InputError):
                validate_labels(value)

    def test_existing_monitors_gain_empty_labels_without_changing_tracking(self):
        with tempfile.TemporaryDirectory() as old:
            with closing(sqlite3.connect(Path(old)/'gitwatch.sqlite3')) as db:
                db.executescript("""
                    CREATE TABLE repos(id INTEGER PRIMARY KEY, full_name TEXT, heads TEXT, initialized INTEGER,
                                       enabled INTEGER, interval_minutes INTEGER, tracking TEXT, revision INTEGER);
                    INSERT INTO repos VALUES(7,'owner/project','{}',1,0,45,'commits',9);
                """)
            for _ in range(2):
                repo = Watcher(old).store.repo(7)
                self.assertEqual(repo['labels'], [])
                self.assertEqual((repo['tracking'], repo['revision'], repo['interval_minutes']), ('commits',9,45))


class MonitorLabelTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.w = Watcher(data.name)
        self.w.github = Mock()
        self.w.github.metadata.side_effect = lambda name: {'full_name':name}
        self.client = create_app(watcher=self.w).test_client()
        self.headers = {'X-GitWatch':'1', 'Accept-Language':'en'}

    def add(self, **body):
        response = self.client.post('/api/repos', headers=self.headers, json={'url':'owner/project', **body})
        self.assertEqual(response.status_code, 201)
        self.repo_id = response.json['id']

    def patch(self, **body):
        response = self.client.patch(f'/api/repos/{self.repo_id}', headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200)

    def test_labels_survive_restart_and_partial_updates(self):
        self.add(labels=['#ГТА','VPN','гта'], tracking='commits')
        self.assertEqual(self.w.store.repo(self.repo_id)['labels'], ['ГТА','VPN'])
        self.patch(revision=0, labels=['Личные проекты'], interval_minutes=30)
        self.patch(revision=1, enabled=False)
        repo = Watcher(self.w.store.directory).store.repos()[0]
        self.assertEqual((repo['labels'],repo['interval_minutes'],repo['enabled']), (['Личные проекты'],30,0))
        self.patch(revision=2, labels=[])
        repo = self.client.get('/api/state').json['repos'][0]
        self.assertEqual((repo['labels'],repo['tracking'],repo['enabled']), ([], 'commits',False))

    def test_invalid_labels_are_localized_and_rejected_before_fetch_or_write(self):
        for labels in ['VPN', ['a,b'], ['x' * 33], [str(n) for n in range(11)]]:
            response = self.client.post('/api/repos', headers=self.headers,
                                        json={'url':'owner/project', 'labels':labels})
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.json['error'].isascii())
        self.w.github.metadata.assert_not_called()
        self.add(labels=['ВПН'])
        for bad in [{'labels':[None], 'revision':0}, {'labels':['ГТА'], 'revision':1}]:
            response = self.client.patch(f'/api/repos/{self.repo_id}', headers={'X-GitWatch':'1'}, json=bad)
            self.assertEqual(response.status_code, 400)
            self.assertFalse(response.json['error'].isascii())
        self.assertEqual(self.w.store.repo(self.repo_id)['labels'], ['ВПН'])

    def test_edit_preserves_schedule_heads_version_and_history(self):
        params = dict(tracking='both', mode='branch', branch='main', interval_minutes=15)
        self.add(**params)
        self.w.github.heads.return_value = {'main':'a'*40}
        release = {'release_id':1, 'tag':'v1', 'kind':'release', 'summary':'', 'url':'https://github.com/owner/project'}
        self.w.github.releases.return_value = [release]
        self.w.check_repo(self.repo_id)
        self.w.github.releases.return_value.append({**release, 'release_id':2, 'tag':'v2'})
        self.w.check_repo(self.repo_id)
        before = self.w.snapshot()['repos'][0]
        self.assertEqual((before['labels'],before['latest_tag']), ([], 'v2'))
        self.w.set_installed(self.repo_id, before['release_key'], True)
        self.w.wake.clear()
        self.patch(revision=0, labels=['ГТА'], **params)
        self.patch(revision=1, labels=['VPN'])
        self.patch(revision=2, labels=['VPN', '#vpn'])
        self.assertFalse(self.w.wake.is_set())
        state = self.client.get('/api/state').json
        self.assertEqual(state['repos'][0], {**before, 'revision':2, 'labels':['VPN'],
                                             'installed':True, 'installed_tag':'v2'})
        self.assertEqual([(e['tag'],e['labels']) for e in state['events']], [('v2',['VPN'])])
        self.w.check_repo(self.repo_id)
        self.assertEqual(len(self.w.store.events()), 1)
        self.w.remove_repo(self.repo_id)
        self.add(labels=['ГТА'], url='owner/other')
        self.assertEqual(self.w.snapshot()['events'][0]['labels'], [])


if __name__ == '__main__':
    unittest.main()
