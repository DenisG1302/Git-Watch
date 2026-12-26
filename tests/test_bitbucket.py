import unittest
from unittest.mock import Mock

from gitwatch.bitbucket import Bitbucket
from gitwatch.clients import RemoteError


NAME = 'bitbucket.org/team/project'
PATH = '/2.0/repositories/team/project'
BRANCHES = PATH + '/refs/branches'
ORIGIN = 'https://api.bitbucket.org'
OLD, NEW = 'a' * 40, 'b' * 40


def ref(name, sha=OLD):
    return {'name':name, 'target':{'hash':sha}}


def commit(sha, parent):
    return {'hash':sha, 'parents':[{'hash':parent}], 'message':'Title\nBody',
            'author':{'raw':'Committer <dev@example.org>', 'user':{'display_name':'Developer'}}}


class BitbucketTests(unittest.TestCase):
    def setUp(self):
        self.api = Bitbucket(Mock(), 'bitbucket.org')
        self.api.get = Mock()

    def heads(self, mode='all', branch=''):
        return self.api.heads({'full_name':NAME, 'mode':mode, 'branch':branch})

    def test_metadata_and_default_head(self):
        self.api.get.return_value = {'full_name':'Team/project', 'description':'Demo',
                                     'mainbranch':ref('main')}
        self.assertEqual(self.api.metadata(NAME), {'full_name':'Team/project', 'description':'Demo',
                                                   'default_branch':'main'})
        self.assertEqual(self.heads('default'), {'main':OLD})
        self.assertEqual(self.api.get.call_count, 2)
        self.assertIn('mainbranch.target.hash', self.api.get.call_args.args[0])
        self.api.get.return_value = {'mainbranch':None}
        self.assertEqual(self.heads('default'), {})
        self.api.get.return_value = {}
        with self.assertRaises(RemoteError):
            self.heads('default')

    def test_specific_branch_escapes_slashes_and_checks_repository_on_404(self):
        missing = RemoteError('missing', status=404)
        self.api.get.side_effect = [ref('feature/#1'), missing, {'full_name':'team/project'},
                                    missing, missing, RemoteError('unavailable', status=503)]
        self.assertEqual(self.heads('branch', 'feature/#1'), {'feature/#1':OLD})
        self.assertEqual(self.api.get.call_args.args[0].partition('?')[0], BRANCHES + '/feature%2F%231')
        self.assertEqual(self.heads('branch', 'gone'), {})
        with self.assertRaises(RemoteError):
            self.heads('branch', 'gone')
        with self.assertRaises(RemoteError):
            self.heads('branch', 'other')
        self.assertEqual(self.api.get.call_count, 6)

    def test_refuses_a_different_repository_or_branch(self):
        with self.assertRaises(RemoteError):
            self.api.check_branch(NAME, '..')
        self.api.get.assert_not_called()
        self.api.get.return_value = ref('develop')
        with self.assertRaises(RemoteError):
            self.api.check_branch(NAME, 'main')
        self.api.get.return_value = {'full_name':'another/project'}
        with self.assertRaises(RemoteError):
            self.api.metadata(NAME)

    def test_branches_follow_opaque_next_link_and_accept_empty_list(self):
        page = BRANCHES + '?fields=values.name%2Cvalues.target.hash&page=next'
        self.api.get.side_effect = [{'values':[ref('a')], 'size':2, 'next':ORIGIN + page},
                                    {'values':[ref('b', NEW)], 'size':2}, {'values':[], 'size':0}]
        self.assertEqual(self.heads(), {'a':OLD, 'b':NEW})
        self.assertEqual(self.api.get.call_args.args[0], page)
        self.assertEqual(self.heads(), {})

    def test_incomplete_or_invalid_pages_never_replace_a_snapshot(self):
        for data in [None, [], {}, {'values':'error'}, {'values':[], 'size':1},
                     {'values':[ref('bad', OLD + 'a')]}, {'values':[ref('a'), ref('a')]},
                     {'values':[ref('a')], 'next':ORIGIN + PATH + '/refs/tags?page=2'},
                     {'values':[ref('a')], 'next':'https://example.org' + BRANCHES + '?page=2'}]:
            with self.subTest(data=data), self.assertRaises(RemoteError):
                self.api.get.return_value = data
                self.heads()
        self.api.get.side_effect = [{'values':[ref('a')], 'size':2, 'next':ORIGIN + BRANCHES + '?page=2'},
                                    {'values':[ref('b')], 'size':3}]
        with self.assertRaises(RemoteError):
            self.heads()

    def test_pagination_loop_stops_before_repeating_the_request(self):
        link = ORIGIN + BRANCHES + '?page=2'
        self.api.get.side_effect = [{'values':[ref('a')], 'next':link}, {'values':[ref('b')], 'next':link}]
        with self.assertRaises(RemoteError):
            self.heads()
        self.assertEqual(self.api.get.call_count, 2)

    def test_large_collections_fail_early(self):
        self.api.get.return_value = {'size':100000, 'values':[ref('a')]}
        with self.assertRaisesRegex(RemoteError, 'Слишком много веток'):
            self.heads()
        with self.assertRaisesRegex(RemoteError, 'страниц'):
            self.api.releases(NAME)
        self.assertEqual(self.api.get.call_count, 2)

    def test_annotated_and_lightweight_tags_sort_by_instant_and_track_retargeting(self):
        stable = {**ref('release/v1+build'), 'date':'2026-03-04T20:00:00-03:00', 'message':' Notes ',
                  'links':{'html':{'href':'https://example.org'}}}
        beta = ref('v2.0.0-beta.1')
        beta['target'].update(date='2026-03-04T22:00:00Z', message='Test build')
        link = ORIGIN + PATH + '/refs/tags?page=2'
        updated = {**stable, 'target':{'hash':NEW}}
        self.api.get.side_effect = [{'values':[stable], 'next':link}, {'values':[beta]}, {'values':[updated]}]
        preview, release = self.api.releases(NAME)
        self.assertEqual((preview['kind'], preview['summary']), ('prerelease', 'Test build'))
        self.assertEqual((release['kind'], release['summary'], release['downloads']), ('release', 'Notes', []))
        self.assertEqual(release['url'], 'https://' + NAME + '/commits/tag/release%2Fv1%2Bbuild')
        self.assertNotEqual(preview['release_id'], release['release_id'])
        self.assertNotEqual(self.api.releases(NAME)[0]['release_id'], release['release_id'])

    def test_invalid_tags_fail_the_snapshot(self):
        for tag in [ref('missing-date'), {**ref('v1'), 'date':'bogus'},
                    {**ref('../x'), 'date':'2026-03-04T22:00:00Z'}]:
            with self.subTest(tag=tag), self.assertRaises(RemoteError):
                self.api.get.return_value = {'values':[tag]}
                self.api.releases(NAME)

    def test_push_details_for_normal_and_rewritten_history(self):
        middle = 'c' * 40
        self.api.get.return_value = {'values':[commit(NEW, middle), commit(middle, OLD)]}
        self.assertEqual(self.api.details(NAME, OLD, NEW),
                         {'summary':'Title', 'author':'Developer', 'commit_count':2, 'kind':'push'})
        self.assertIn(f'/commits?include={NEW}&exclude={OLD}', self.api.get.call_args.args[0])
        self.api.get.return_value = {'values':[commit(NEW, middle)]}
        self.assertEqual(self.api.details(NAME, OLD, NEW)['kind'], 'rewrite')
        self.api.get.side_effect = [{'values':[]}, commit(NEW, middle)]
        result = self.api.details(NAME, OLD, NEW)
        self.assertEqual((result['kind'], result['commit_count'], result['summary']), ('rewrite', 0, 'Title'))

    def test_large_push_uses_merge_base_instead_of_walking_history(self):
        self.api.get.side_effect = [{'values':[commit(NEW, 'c' * 40)], 'next':'more'}, {'hash':OLD}]
        result = self.api.details(NAME, OLD, NEW)
        self.assertEqual((result['kind'], result['commit_count']), ('push', None))
        self.assertIn('/merge-base/', self.api.get.call_args.args[0])
        self.assertEqual(self.api.get.call_count, 2)

    def test_unavailable_details_do_not_block_the_branch_update(self):
        self.api.get.side_effect = RemoteError('offline')
        self.assertEqual(self.api.details(NAME, OLD, NEW),
                         {'summary':'', 'author':'', 'commit_count':None, 'kind':'push'})
        self.assertEqual(self.api.get.call_count, 1)

    def test_new_branch_or_unavailable_comparison_still_shows_commit(self):
        row = commit(NEW, OLD)
        del row['author']['user']
        self.api.get.side_effect = [row, RemoteError('missing', status=404), row]
        for old in ['', OLD]:
            result = self.api.details(NAME, old, NEW)
            self.assertIn(PATH + '/commit/' + NEW, self.api.get.call_args.args[0])
            self.assertEqual((result['summary'], result['author']), ('Title', 'Committer'))
            self.assertIsNone(result['commit_count'])
