import unittest
from unittest.mock import Mock, call

from gitwatch.clients import RemoteError
from gitwatch.gitlab import GitLab


HOST = 'gitlab.com'
NAME = HOST + '/group/subgroup/project'
PATH = '/api/v4/projects/group%2Fsubgroup%2Fproject'
META = {'path_with_namespace':'group/subgroup/Project', 'default_branch':'main', 'description':'Hello'}
OLD, MID, NEW = 'a' * 40, 'b' * 40, 'c' * 40


def branch(name, sha):
    return {'name':name, 'commit':{'id':sha}}


def release(tag, **extra):
    return {'tag_name':tag, 'created_at':'2025-01-01T10:00:00Z', 'released_at':'2025-01-01T12:00:00Z',
            **extra}


class GitLabTests(unittest.TestCase):
    def setUp(self):
        self.api = GitLab(Mock(), HOST)
        self.api.get = Mock()
        self.api.page = Mock()

    def test_metadata_encodes_nested_namespace_and_keeps_canonical_case(self):
        self.api.get.return_value = META
        self.assertEqual(self.api.metadata(NAME),
                         {'full_name':'group/subgroup/Project', 'default_branch':'main', 'description':'Hello'})
        self.api.get.assert_called_once_with(PATH)
        for bad in [None, {}, {**META, 'path_with_namespace':'elsewhere/repo'}, {**META, 'default_branch':'..'}]:
            with self.subTest(bad=bad), self.assertRaises(RemoteError):
                self.api.get.return_value = bad
                self.api.metadata(NAME)

    def test_branch_pages_use_local_offsets_and_never_request_server_urls(self):
        self.api.page.side_effect = [
            ([branch('feature/sub', OLD)], {'x-next-page':'2', 'Link':'<https://elsewhere.test>; rel="next"'}),
            ([branch('main', NEW)], {'X-Next-Page':'', 'X-Total':'2'}),
        ]
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'all'}), {'feature/sub':OLD, 'main':NEW})
        self.assertEqual(self.api.page.call_args_list, [
            call(PATH+'/repository/branches?per_page=100&page=1'),
            call(PATH+'/repository/branches?per_page=100&page=2'),
        ])

    def test_no_partial_heads_on_malformed_oversized_or_incomplete_pages(self):
        head = branch('main', OLD)
        for page in [([head], {'X-Total':'30000'}), ([head], {'X-Next-Page':'1'}),
                     ([head], {'X-Total':'3'}), ([head, head], {}), ([branch('main', 'short')], {}),
                     ([branch('main', None)], {}), ([None], {}), ({'message':'error'}, {})]:
            with self.subTest(page=page), self.assertRaises(RemoteError):
                self.api.page.return_value = page
                self.api.heads({'full_name':NAME, 'mode':'all'})

    def test_missing_pagination_headers_and_changing_branch_count(self):
        first = [branch('topic/'+str(n), OLD) for n in range(100)]
        last = [branch('main', NEW)]
        self.api.page.side_effect = [(first, {}), (last, {}), (first, {'X-Total':'102'}), (last, {})]
        repo = {'full_name':NAME, 'mode':'all'}
        self.assertEqual(len(self.api.heads(repo)), 101)
        with self.assertRaises(RemoteError):
            self.api.heads(repo)

    def test_default_and_single_branch_are_fetched_directly(self):
        self.api.get.side_effect = [META, branch('main', OLD), branch('feature/sub+1', NEW)]
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'default'}), {'main':OLD})
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'branch', 'branch':'feature/sub+1'}),
                         {'feature/sub+1':NEW})
        self.assertEqual(self.api.get.call_args_list, [
            call(PATH), call(PATH+'/repository/branches/main'),
            call(PATH+'/repository/branches/feature%2Fsub%2B1'),
        ])
        self.api.page.assert_not_called()

    def test_branch_deletion_requires_accessible_project(self):
        repo = {'full_name':NAME, 'mode':'branch', 'branch':'obsolete'}
        missing = RemoteError('missing', status=404)
        self.api.get.side_effect = [missing, META, missing, missing, branch('unrelated', OLD)]
        self.assertEqual(self.api.heads(repo), {})
        with self.assertRaises(RemoteError):
            self.api.heads(repo)
        with self.assertRaises(RemoteError):
            self.api.check_branch(NAME, 'obsolete')

    def test_empty_repository_has_no_default_head(self):
        self.api.get.return_value = {**META, 'default_branch':None}
        self.api.page.return_value = [], {'X-Total':'0', 'X-Next-Page':''}
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'default'}), {})
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'all'}), {})
        self.api.get.assert_called_once_with(PATH)
        self.api.page.assert_called_once_with(PATH+'/repository/branches?per_page=100&page=1')
        self.api.get.return_value = {'path_with_namespace':META['path_with_namespace']}
        with self.assertRaises(RemoteError):
            self.api.heads({'full_name':NAME, 'mode':'default'})

    def test_releases_are_sorted_by_instant_and_only_include_published_releases(self):
        first = release('v1', released_at='2025-01-01T14:30:00+03:00')
        second = release('v2-rc1')
        self.api.page.side_effect = [
            ([release('v4', upcoming_release=True), release('v3', released_at='2999-01-01T00:00:00Z'), second],
             {'X-Next-Page':'2'}),
            ([second, first], {}),
        ]
        records = self.api.releases(NAME)
        self.assertEqual([(r['tag'], r['kind']) for r in records], [('v1','release'), ('v2-rc1','prerelease')])
        self.assertEqual(self.api.page.call_args_list, [
            call(PATH+'/releases?per_page=100&page=1'), call(PATH+'/releases?per_page=100&page=2')])

    def test_release_links_are_confined_to_project_and_tag(self):
        release_url = 'https://' + NAME + '/-/releases/releases%2Fv1'
        base = release_url + '/downloads/'
        links = [base+'file.zip', base+'%2e%2e/other', 'https://other.example/file.zip',
                 'https://'+NAME+'/-/releases/v2/downloads/file.zip']
        row = release('releases/v1', name='Version', description='Changes', _links={'self':'https://other.test'},
                      assets={'links':[{'name':'Package', 'direct_asset_url':link} for link in links]})
        self.api.page.return_value = [row], {}
        record, = self.api.releases(NAME)
        self.assertEqual(record['url'], release_url)
        self.assertEqual(record['summary'], 'Version\nChanges')
        self.assertEqual(record['downloads'], [{'name':'Package', 'url':base+'file.zip'}])
        row['description'] = 'Edited'
        self.assertEqual(record['release_id'], self.api.releases(NAME)[0]['release_id'])
        row['created_at'] = '2025-01-01T11:00:00Z'
        self.assertNotEqual(record['release_id'], self.api.releases(NAME)[0]['release_id'])

    def test_empty_releases_do_not_fall_back_to_tags_or_hide_access_errors(self):
        self.api.page.side_effect = [([], {}), RemoteError('forbidden', status=403)]
        self.assertEqual(self.api.releases(NAME), [])
        with self.assertRaises(RemoteError):
            self.api.releases(NAME)
        self.api.get.assert_not_called()
        self.assertEqual(self.api.page.call_args_list, [call(PATH+'/releases?per_page=100&page=1')] * 2)

    def test_malformed_releases_do_not_overwrite_baseline(self):
        for row in [release('..'), release('v1', released_at='2025-01-01'), release('v1', assets=[]), {}]:
            self.api.page.return_value = [row], {}
            with self.subTest(row=row), self.assertRaises(RemoteError):
                self.api.releases(NAME)

    def test_commit_range_counts_new_commits_and_detects_rewritten_history(self):
        head = {'id':NEW, 'message':'Change\nBody', 'author_name':'Dev', 'parent_ids':[MID]}
        self.api.get.return_value = [{'id':MID, 'parent_ids':[OLD]}, head]
        self.assertEqual(self.api.details(NAME, OLD, NEW),
                         {'author':'Dev', 'summary':'Change', 'kind':'push', 'commit_count':2})
        self.api.get.assert_called_once_with(PATH+f'/repository/commits?ref_name={OLD}..{NEW}&per_page=100')
        self.api.get.return_value = [head]
        self.assertEqual(self.api.details(NAME, OLD, NEW)['kind'], 'rewrite')
        self.api.get.side_effect = [[head] * 100, {'id':MID}]
        change = self.api.details(NAME, OLD, NEW)
        self.assertIsNone(change['commit_count'])
        self.assertEqual(change['kind'], 'rewrite')
        self.api.get.assert_called_with(PATH+f'/repository/merge_base?refs[]={OLD}&refs[]={NEW}')

    def test_rollback_new_branch_and_unavailable_commit(self):
        head = {'id':NEW, 'title':'New tip'}
        self.api.get.side_effect = [[], head, head, RemoteError('missing')]
        change = self.api.details(NAME, OLD, NEW)
        self.assertEqual((change['kind'],change['commit_count'],change['summary']), ('rewrite',0,'New tip'))
        self.assertEqual(self.api.details(NAME, '', NEW)['summary'], 'New tip')
        self.api.get.assert_called_with(PATH+'/repository/commits/'+NEW+'?stats=false')
        self.assertEqual(self.api.details(NAME, '', NEW)['summary'], '')
