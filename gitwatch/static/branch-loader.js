'use strict';

// Keep a late response from replacing choices for a different repository.
class GitWatchBranchLoader {
  // The form uses the same URL rules for the name hint and automatic branch lookup.
  static projectName(url) {
    if (url.length > 300) return '';
    const match = url.trim().match(/^(?:(?:https:\/\/)?(github\.com|git\.gtahub\.st)\/)?([\w.-]{1,40})\/([\w.-]+)(?:\/releases)?\/?$/i);
    if (!match) return '';
    const [, host, owner, project] = match;
    if (owner === '.' || owner === '..') return '';
    if (host?.toLowerCase() !== 'git.gtahub.st' && !/^[a-z0-9][a-z0-9-]{0,38}$/i.test(owner)) return '';
    const name = project.replace(/\.git$/, '');
    return name === '.' || name === '..' || name.length > 100 ? '' : name;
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
