"""Read public Git upload-pack advertisements without fetching any objects."""
import re

from .clients import PublicClient, valid_ref
from .hosts import repo_path


class GitRefs(PublicClient):
    def _refs(self, name):
        path = '/' + repo_path(name)
        if self.host == 'gitverse.ru':
            path += '.git'
        data = self.raw(path + '/info/refs?service=git-upload-pack',
                        'application/x-git-upload-pack-advertisement')
        marker = b'001e# service=git-upload-pack\n0000'
        if not data.startswith(marker):
            raise self.invalid()
        offset = len(marker)
        heads, default = {}, ''
        while offset < len(data):
            try:
                prefix = data[offset:offset+4]
                if not re.fullmatch(rb'[0-9a-fA-F]{4}', prefix):
                    raise self.invalid()
                size = int(prefix, 16)
                if size == 0 and offset+4 == len(data):
                    return heads, default
                if size < 5 or offset+size > len(data):
                    raise self.invalid()
                line = data[offset+4:offset+size].decode('utf-8').rstrip('\n')
                offset += size
                ref, _, caps = line.partition('\0')
                sha, label = ref.split(' ', 1)
            except ValueError:
                raise self.invalid() from None
            if not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', sha):
                raise self.invalid()
            for item in caps.split():
                if item.startswith('symref=HEAD:refs/heads/'):
                    default = item.removeprefix('symref=HEAD:refs/heads/')
            if label.startswith('refs/heads/'):
                branch = label.removeprefix('refs/heads/')
                if not valid_ref(branch) or branch in heads:
                    raise self.invalid()
                heads[branch] = sha
        # A truncated advertisement must never look like deleted branches.
        raise self.invalid()

    def metadata(self, name):
        _, default = self._refs(name)
        return {'full_name':repo_path(name), 'default_branch':default, 'description':''}

    def heads(self, repo):
        heads, default = self._refs(repo['full_name'])
        if repo['mode'] == 'all':
            return heads
        if repo['mode'] == 'default' and heads and default not in heads:
            raise self.invalid()
        branch = default if repo['mode'] == 'default' else repo['branch']
        return {branch:heads[branch]} if branch in heads else {}

    def check_branch(self, name, branch):
        heads, _ = self._refs(name)
        if branch not in heads:
            raise self.unavailable(404)
        return heads[branch]

    def details(self, name, old, new):
        return {'summary':'', 'author':'', 'commit_count':None, 'kind':'push'}
