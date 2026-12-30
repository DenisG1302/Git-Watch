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

  // Group by the alphabetically first label irrespective of entry order.
  // Keep unlabeled items last in either direction and preserve recency on ties.
  function order(items, mode, locale) {
    if (mode !== 'asc' && mode !== 'desc') return items;
    const compare = comparator(locale);
    const first = item => [...item.labels].sort(compare)[0];
    const rows = items.map(item => ({item, label:first(item)}));
    rows.sort((a,b) => {
      if (!a.label || !b.label) return Number(!a.label) - Number(!b.label);
      return (mode === 'asc' ? 1 : -1) * compare(a.label,b.label);
    });
    return rows.map(row => row.item);
  }

  return {clean,key,collect,merge,matches,order};
})();

if (typeof module !== 'undefined' && module.exports) module.exports = GitWatchLabels;
