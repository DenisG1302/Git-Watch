'use strict';

// Keep a late response from replacing choices for a different repository.
class GitWatchBranchLoader {
  // The server provides the complete host registry. The original two hosts
  // are available before the dashboard's initial state request completes.
  static hosts = {'github.com':{kind:'github'}, 'git.gtahub.st':{kind:'forgejo'}};
  static parse(url) {
    if (!url || url.length > 300) return null;
    const clean = url.trim().replace(/\/$/, '');
    const https = /^https:\/\//i.test(clean);
    const parts = clean.replace(/^https:\/\//i, '').split('/');
    let host = parts[0].toLowerCase();
    if (Object.hasOwn(this.hosts, host)) parts.shift();
    else if (https) return null;
    else host = 'github.com';
    const {kind} = this.hosts[host];
    if (kind === 'gitflic' && parts.shift() !== 'project') return null;
    if (kind === 'gitlab') {
      if (parts.slice(-2).join('/') === '-/releases') parts.splice(-2);
      if (parts.includes('-')) return null;
    } else {
      const suffix = {gitflic:'release',sourcehut:'refs',bitbucket:'src'}[kind] || 'releases';
      if (parts.length === 3 && parts[2] === suffix) parts.pop();
      if (parts.length !== 2) return null;
    }
    if (parts.length < 2) return null;
    if (kind === 'sourcehut') {
      if (!parts[0].startsWith('~')) return null;
      parts[0] = parts[0].slice(1);
    }
    if (kind === 'github' && !/^[a-z0-9][a-z0-9-]{0,38}$/i.test(parts[0])) return null;
    if (kind === 'forgejo' && parts[0].length > 40) return null;
    parts[parts.length-1] = parts.at(-1).replace(/\.git$/, '');
    if (parts.some(p=>p === '.' || p === '..' || !/^[\w.-]{1,100}$/.test(p))) return null;
    return {host, project:parts.at(-1)};
  }
  static projectName(url) {
    return this.parse(url)?.project || '';
  }
  constructor(fetcher, onChange, messages = {}) {
    this.fetcher = fetcher;
    this.onChange = onChange;
    this.messages = messages;
    this.sequence = 0;
    this.reset();
  }
  reset(url = '') {
    this.sequence += 1;
    this.state = {url, branches:[], defaultBranch:'', loading:false, loaded:false, error:''};
    this.onChange?.(this.state);
  }
  async load(url) {
    const sequence = ++this.sequence;
    this.state = {url, branches:[], defaultBranch:'', loading:true, loaded:false, error:''};
    this.onChange?.(this.state);
    try {
      const data = await this.fetcher(url);
      if (sequence !== this.sequence) return;
      if (!Array.isArray(data.branches) || !data.branches.every(branch => typeof branch === 'string')) {
        throw new Error(this.messages.invalid?.() || 'Could not read the branch list. Refresh the list.');
      }
      this.state = {url, branches:data.branches, defaultBranch:data.default_branch || '', loading:false, loaded:true, error:''};
    } catch (error) {
      if (sequence !== this.sequence) return;
      this.state = {url, branches:[], defaultBranch:'', loading:false, loaded:false, error:error.message || this.messages.failed?.() || 'Could not load branches.'};
    }
    this.onChange?.(this.state);
  }
}
if (typeof module !== 'undefined' && module.exports) module.exports = GitWatchBranchLoader;
