const {test}=require('node:test');
const assert=require('node:assert/strict');
const labels=require('../gitwatch/static/labels.js');
const cases=[
  {id:5,labels:['ГТА','ВПН']},
  {id:4,labels:[]},
  {id:3,labels:['гта']},
  {id:2,labels:['Впн']},
  {id:1,labels:['Альфа']},
];
const ids=items=>items.map(item=>item.id);

test('custom tags accept Cyrillic and multiple words, ignoring case and optional hashes',()=>{
  assert.deepEqual(labels.merge(['ВПН'],' #впн,  ГТА, #Игры  для ПК ,,'),['ВПН','ГТА','Игры для ПК']);
  assert.deepEqual(labels.merge([], 'e\u0301,É'),['é']);
  assert.deepEqual(labels.merge([], '🔥'.repeat(32)),['🔥'.repeat(32)]);
  assert.throws(()=>labels.merge([],'a'.repeat(33)),/labelInvalid/);
  assert.throws(()=>labels.merge([],'#'),/labelInvalid/);
  assert.throws(()=>labels.merge([],Array.from({length:11},(_,i)=>i).join(',')),/labelLimit/);
});

test('filter on any chosen tag and separately on untagged monitors',()=>{
  const results=(...values)=>ids(cases.filter(({labels:list})=>labels.matches(list,new Set(values))));
  assert.deepEqual(results('гта'),[5,3]);
  assert.deepEqual(results('гта','впн'),[5,3,2]);
  assert.deepEqual(results(''),[4]);
  assert.deepEqual(results(),[5,4,3,2,1]);
  const {options,untagged}=labels.collect(cases,'ru');
  assert.equal(untagged,1);
  assert.deepEqual(options.map(row=>[row.id,row.count]),[['альфа',1],['впн',2],['гта',2]]);
});

test('sorting by first alphabetical tag is stable, reversible and leaves untagged last',()=>{
  assert.deepEqual(ids(labels.order(cases,'asc','ru')),[1,5,2,3,4]);
  assert.deepEqual(ids(labels.order(cases,'desc','ru')),[3,5,2,1,4]);
  assert.deepEqual(ids(labels.order(cases,'recent','ru')),[5,4,3,2,1]);
  assert.deepEqual(cases[0].labels,['ГТА','ВПН']);
  assert.deepEqual(ids(labels.order([{id:1,labels:['tag 10']},{id:2,labels:['Tag 2']}],'asc','en')),[2,1]);
});
