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

test('group by first alphabetical tag, preserving recency within each group and showing each item once',()=>{
  const grouped=labels.groups(cases,'ru');
  assert.deepEqual(grouped.map(g=>[g.id,g.label,ids(g.items)]),[
    ['альфа','Альфа',[1]],['впн','ВПН',[5,2]],['гта','ГТА',[3]],['','',[4]]
  ]);
  assert.deepEqual(cases[0].labels,['ГТА','ВПН']);
  assert.deepEqual(ids(cases),[5,4,3,2,1]);
});

test('filtering by selected tags groups a monitor only under the first selected match',()=>{
  const groups=(...values)=>{
    const selected=new Set(values);
    const filtered=cases.filter(item=>labels.matches(item.labels,selected));
    return labels.groups(filtered,'ru',selected).map(group=>[group.id,ids(group.items)]);
  };
  assert.deepEqual(groups('гта'),[['гта',[5,3]]]);
  assert.deepEqual(groups('гта','впн'),[['впн',[5,2]],['гта',[3]]]);
  assert.deepEqual(groups('','гта'),[['гта',[5,3]],['',[4]]]);
  assert.deepEqual(groups(''),[['',[4]]]);
  assert.deepEqual(groups('missing'),[]);
});

test('group titles merge case and Unicode variants and sort numbers naturally',()=>{
  const rows=[
    {id:6,labels:[]},{id:5,labels:['Tag 10']},{id:4,labels:['Tag 2']},
    {id:3,labels:[]},{id:2,labels:['É']},{id:1,labels:['e\u0301','Tag 10']},
  ];
  assert.deepEqual(labels.groups(rows,'en').map(g=>[g.id,ids(g.items)]),[
    ['é',[2,1]],['tag 2',[4]],['tag 10',[5]],['',[6,3]]
  ]);
  assert.deepEqual(labels.groups([],'en'),[]);
  assert.deepEqual(ids(labels.groups([cases[0]],'ru')),['впн']);
});

test('grouping preferences are independent per page and stored as plain strings',()=>{
  const values=new Map();
  const storage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)};
  assert.equal(labels.writeOrder(storage,'overview','grouped'),true);
  assert.equal(labels.writeOrder(storage,'activity','recent'),true);
  assert.equal(values.get('gitwatch.order.overview'),'grouped');
  assert.equal(values.get('gitwatch.order.activity'),'recent');
  assert.equal(labels.readOrder(storage,'overview'),'grouped');
  assert.equal(labels.readOrder(storage,'activity'),'recent');
  assert.equal(labels.writeOrder(storage,'overview','invalid'),false);
  assert.equal(labels.readOrder(storage,'overview'),'grouped');
});

test('legacy tag sorting maps to grouping and unknown modes fall back to recent',()=>{
  for(const saved of ['asc','desc']){
    assert.equal(labels.readOrder({getItem:()=>saved},'overview'),'grouped');
  }
  for(const saved of [null,undefined,'','{','custom',{},'unknown']){
    assert.equal(labels.readOrder({getItem:()=>saved},'activity'),'recent');
  }
});

test('missing or blocked storage cannot break grouping',()=>{
  const blocked={getItem(){throw Error('blocked')},setItem(){throw Error('full')}};
  for(const storage of [null,undefined,{},blocked]){
    assert.equal(labels.readOrder(storage,'overview'),'recent');
    assert.equal(labels.writeOrder(storage,'overview','grouped'),false);
  }
});
