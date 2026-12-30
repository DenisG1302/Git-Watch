'use strict';

// Monitor labels never participate in Git release/tag detection.
const GitWatchLabels = (() => {
  const clean = value => value.normalize('NFC').trim().replace(/^#/, '').trim().replace(/\s+/gu, ' ');
  const key = value => value.normalize('NFC').toLowerCase();
  const comparator = locale => new Intl.Collator(locale, {numeric:true, sensitivity:'accent'}).compare;

  function collect(items, locale) {
    const labels = new Map();
    let untagged = 0;
    for (const item of items) {
      if (!item.labels.length) untagged++;
      for (const label of item.labels) {
        const id = key(label);
        if (!labels.has(id)) labels.set(id, {id, label, count:0});
        labels.get(id).count++;
      }
    }
    const compare = comparator(locale);
    return {options:[...labels.values()].sort((a,b) => compare(a.label,b.label)), untagged};
  }

  function merge(labels, input) {
    const values = new Map(labels.map(label => [key(label), label]));
    for (const part of input.split(',')) {
      if (!part.trim()) continue;
      const label = clean(part);
      if (!label || label.startsWith('#') || [...label].length > 32) throw new Error('labelInvalid');
      if (!values.has(key(label))) values.set(key(label), label);
      if (values.size > 10) throw new Error('labelLimit');
    }
    return [...values.values()];
  }

  function matches(labels, selected) {
    if (!selected.size) return true;
    if (!labels.length) return selected.has('');
    return labels.some(label => selected.has(key(label)));
  }

  // A monitor appears once, under its first matching label in locale order.
  function groups(items, locale, selected = new Set()) {
    const {options} = collect(items, locale);
    const result = options.map(({id,label}) => ({id, label, items:[]}));
    const ranks = new Map(result.map(({id},index) => [id, index]));
    result.push({id:'', label:'', items:[]});
    for (const item of items) {
      const ids = item.labels.length ? item.labels.map(key) : [''];
      const matches = selected.size ? ids.filter(id => selected.has(id)) : ids;
      if (!matches.length) continue;
      const first = Math.min(...matches.map(id => ranks.get(id) ?? options.length));
      result[first].items.push(item);
    }
    return result.filter(group => group.items.length);
  }

  const storageKey = page => 'gitwatch.order.' + page;

  function readOrder(storage, page) {
    try {
      const mode = storage?.getItem(storageKey(page));
      return ['grouped','asc','desc'].includes(mode) ? 'grouped' : 'recent';
    } catch {
      return 'recent';
    }
  }

  function writeOrder(storage, page, mode) {
    if (!storage || (mode !== 'recent' && mode !== 'grouped')) return false;
    try {
      storage.setItem(storageKey(page), mode);
      return true;
    } catch {
      return false;
    }
  }

  return {clean,key,collect,merge,matches,groups,readOrder,writeOrder};
})();

if (typeof module !== 'undefined' && module.exports) module.exports = GitWatchLabels;
