import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

from gitwatch.avatars import MAX_BYTES, AvatarCache
from gitwatch.web import create_app


URL = 'https://avatars.githubusercontent.com/u/12345?s=160&v=4'
GTAHUB_PATH = '/avatars/ab54cbf9e32057056de9913ba2516653'
GTAHUB_URL = 'https://git.gtahub.st' + GTAHUB_PATH
PNG = b'\x89PNG\r\n\x1a\n' + bytes(64)


def response(status=200, data=PNG, mime='image/png', **headers):
    result = MagicMock(status_code=status, headers={'Content-Type':mime, **headers})
    result.__enter__.return_value = result
    result.iter_content.return_value = [data]
    return result


class AvatarTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = create_app(temp.name)
        self.client = self.app.test_client()
        self.store = self.app.extensions['watcher'].store
        with self.store.transaction() as db:
            db.execute("INSERT INTO repos (full_name,url) VALUES ('Owner/project','https://github.com/Owner/project')")
            settings = self.store.settings(db)
            settings['github_token'] = 'private-test-token'
            self.store.save_settings(settings, db)
        session = patch('gitwatch.avatars.requests.Session')
        self.addCleanup(session.stop)
        self.session = session.start().return_value.__enter__.return_value
        self.get = self.session.get
        self.get.side_effect = [response(302, Location=URL), response()]

    def test_only_visible_owners_can_be_fetched_even_after_cache_fill(self):
        for owner in ('unwatched', 'own', 'owner.example', 'owner%3Fx', '%C3%A9', 'a'*40, 'owner%25'):
            self.assertEqual(self.client.get('/api/avatars/'+owner).status_code, 404)
        self.get.assert_not_called()
        image = self.client.get('/api/avatars/OWNER')
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.data, PNG)
        self.assertEqual(image.mimetype, 'image/png')
        self.assertTrue(image.cache_control.private)
        self.assertGreater(image.cache_control.max_age, 0)
        self.assertEqual(image.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(self.client.get('/api/avatars/owner').data, PNG)
        self.assertTrue(self.client.get('/api/state').cache_control.no_store)
        self.assertFalse(self.session.trust_env)
        self.assertEqual([call.args[0] for call in self.get.call_args_list],
                         ['https://github.com/owner.png?size=160', URL])
        for call in self.get.call_args_list:
            self.assertFalse(call.kwargs['allow_redirects'])
            self.assertTrue(call.kwargs['stream'])
            self.assertNotIn('private-test-token', str(call))
        with self.store.transaction() as db:
            db.execute('DELETE FROM repos')
        self.assertEqual(self.client.get('/api/avatars/owner').status_code, 404)

    def test_gtahub_uses_a_separate_cache_and_public_same_host_requests(self):
        with self.store.transaction() as db:
            db.execute("""INSERT INTO repos (full_name,url) VALUES
                       ('git.gtahub.st/Owner/project','https://git.gtahub.st/Owner/project')""")
        other_png = PNG + b'gtahub'
        self.get.side_effect = [response(302, Location=URL), response(),
                                response(303, Location=GTAHUB_PATH), response(data=other_png)]
        self.assertEqual(self.client.get('/api/avatars/owner').data, PNG)
        image = self.client.get('/api/avatars/git.gtahub.st/OWNER')
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.mimetype, 'image/png')
        self.assertTrue(image.cache_control.private)
        self.assertEqual(image.data, other_png)
        self.assertEqual(self.client.get('/api/avatars/git.gtahub.st/owner').data, other_png)
        self.assertEqual(self.client.get('/api/avatars/owner').data, PNG)
        self.assertFalse(self.session.trust_env)
        self.assertEqual([call.args[0] for call in self.get.call_args_list],
                         ['https://github.com/owner.png?size=160', URL,
                          'https://git.gtahub.st/owner.png', GTAHUB_URL])
        for call in self.get.call_args_list:
            self.assertFalse(call.kwargs['allow_redirects'])
            self.assertTrue(call.kwargs['stream'])
            self.assertNotIn('private-test-token', str(call))
        self.assertNotIn('private-test-token', str(self.session.headers.mock_calls))
        with self.store.transaction() as db:
            db.execute("DELETE FROM repos WHERE full_name='git.gtahub.st/Owner/project'")
        self.assertEqual(self.client.get('/api/avatars/git.gtahub.st/owner').status_code, 404)

    def test_gtahub_owner_validation_and_literal_prefix(self):
        owner = 'a.b-c_' + 'x'*34
        invalid = ('.', '..', 'a'*41, 'тест', 'bad/user')
        with self.store.transaction() as db:
            db.executemany("INSERT INTO repos (full_name,url) VALUES (?,'https://git.gtahub.st')",
                           [('git.gtahub.st/' + login + '/project',)
                            for login in (owner, 'OrgAName', *invalid)])
        for key in ('git.gtahub.st', 'OrgAName', 'other.host/OrgAName', 'git.gtahub.st/Org_Name',
                    'git.gtahub.st/owner', 'git.gtahub.st/Org%25Name',
                    *('git.gtahub.st/' + login for login in invalid)):
            with self.subTest(key=key):
                self.assertEqual(self.client.get('/api/avatars/' + key).status_code, 404)
        self.get.assert_not_called()
        self.get.side_effect = [response(303, Location=GTAHUB_URL), response()]
        self.assertEqual(self.client.get('/api/avatars/git.gtahub.st/' + owner).data, PNG)
        self.assertEqual(self.get.call_args_list[0].args[0], 'https://git.gtahub.st/' + owner + '.png')

    def test_history_only_includes_the_latest_sixty_events(self):
        insert = """INSERT INTO events (full_name,branch,kind,url,created,delivery,generation)
                    VALUES (?,'main','push','https://github.com',1,'sent',0)"""
        with self.store.transaction() as db:
            db.execute(insert, ('Old/project',))
            db.execute(insert, ('git.gtahub.st/Old/project',))
            db.execute(insert, ('git.gtahub.st/Org_name/project',))
            db.executemany(insert, [('Recent/example',)]*59)
        self.assertEqual(self.client.get('/api/avatars/old').status_code, 404)
        self.assertEqual(self.client.get('/api/avatars/git.gtahub.st/old').status_code, 404)
        self.get.assert_not_called()
        self.assertEqual(self.client.get('/api/avatars/recent').data, PNG)
        self.get.side_effect = [response(303, Location=GTAHUB_PATH), response()]
        self.assertEqual(self.client.get('/api/avatars/git.gtahub.st/org_name').data, PNG)

    def test_untrusted_redirects_and_chained_redirects_are_not_followed(self):
        for target in ('http://avatars.githubusercontent.com/u/1',
                       'https://avatars.githubusercontent.com.example.org/u/1',
                       'https://avatars.githubusercontent.com@other.example/u/1',
                       'https://avatars.githubusercontent.com/u/1/../2',
                       'https://avatars.githubusercontent.com/u/1?url=other',
                       'https://avatars.githubusercontent.com/owner', GTAHUB_URL):
            with self.subTest(target=target):
                self.get.reset_mock()
                self.get.side_effect = [response(302, Location=target)]
                self.assertIsNone(AvatarCache().get('owner'))
                self.get.assert_called_once()
        self.get.reset_mock()
        self.get.side_effect = [response(302, Location=URL), response(302, Location=URL)]
        self.assertIsNone(AvatarCache().get('owner'))
        self.assertEqual(self.get.call_count, 2)

    def test_gtahub_rejects_untrusted_redirects_without_falling_back_to_github(self):
        for target in (URL, 'http://git.gtahub.st' + GTAHUB_PATH, '//git.gtahub.st' + GTAHUB_PATH,
                       'https://git.gtahub.st.example.org' + GTAHUB_PATH,
                       'https://git.gtahub.st@other.example' + GTAHUB_PATH,
                       GTAHUB_PATH + '?other', GTAHUB_PATH + '/../other', '/avatars/unknown'):
            with self.subTest(target=target):
                self.get.reset_mock()
                self.get.side_effect = [response(303, Location=target)]
                self.assertIsNone(AvatarCache().get('git.gtahub.st/owner'))
                self.get.assert_called_once()
        for invalid in (response(302, Location=GTAHUB_URL), response(data=PNG+bytes(MAX_BYTES)),
                        response(mime='image/svg+xml'), response(404)):
            self.get.reset_mock()
            self.get.side_effect = [response(303, Location=GTAHUB_PATH), invalid]
            cache = AvatarCache()
            self.assertIsNone(cache.get('git.gtahub.st/owner'))
            self.assertIsNone(cache.get('git.gtahub.st/owner'))
            self.assertEqual(self.get.call_count, 2)

    def test_invalid_images_and_failed_fetches_fall_back_without_repeating_requests(self):
        too_large = response(**{'Content-Length':str(MAX_BYTES+1)})
        for invalid in (too_large, response(data=PNG+bytes(MAX_BYTES)), response(mime='image/svg+xml'),
                        response(data=b'<html>'), response(404), requests.Timeout()):
            self.get.reset_mock()
            self.get.side_effect = [response(302, Location=URL), invalid]
            cache = AvatarCache()
            self.assertIsNone(cache.get('owner'))
            self.assertIsNone(cache.get('owner'))
            self.assertEqual(self.get.call_count, 2)
        too_large.iter_content.assert_not_called()

    def test_timeout_does_not_cache_a_failure_forever(self):
        self.get.side_effect = [requests.Timeout(),response(302, Location=URL),response()]
        with patch('gitwatch.avatars.monotonic',return_value=1) as clock:
            failed = self.client.get('/api/avatars/owner')
            self.assertEqual(failed.status_code, 404)
            self.assertTrue(failed.cache_control.no_store)
            clock.return_value += 121
            self.assertEqual(self.client.get('/api/avatars/owner').data, PNG)
