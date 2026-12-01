/* Focused real-component smoke runner, independent of Vitest's platform-specific native binding. */
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const root = path.resolve(__dirname, '..')
const { Window } = require(path.join(root, 'node_modules/happy-dom'))
const window = new Window()
for (const key of ['window','document','navigator','Node','Element','HTMLElement','SVGElement','Event','MouseEvent']) {
  Object.defineProperty(globalThis, key, { configurable: true, value: key === 'window' ? window : window[key] })
}
const { mount, flushPromises } = require(path.join(root, 'node_modules/@vue/test-utils'))
const compiler = require(path.join(root, 'node_modules/@vue/compiler-sfc'))
const esbuild = require(path.join(root, 'node_modules/esbuild'))
const entry = id => ({ id, title: id === 'salt' ? '食盐和钠' : '天然膳食纤维', text: '<img src=x onerror=alert(1)>候选正文', source_id: 'WHO:test',
  source_url: 'https://www.who.int/source', review_status: 'pending_review', kind: 'source_excerpt', content_hash: 'a'.repeat(64), batch: 'official',
  population_tags: ['成人'], numeric_basis: { operator: '<', value: 5, unit: 'g', period: '每日' }, source_quote: 'source text' })
const catalog = () => ({ items: [entry('salt'),entry('fibre')], page: 0, size: 12, total: 2, total_pages: 1,
  summary: { records: 8, sources: 2, statuses: { pending_review: 8 } }, scope: 'review_batch_files' })
const api = globalThis.__knowledgeApi = { list: async () => catalog(), detail: async id => entry(id) }
const cases = []
async function check(name, action) { await action(); cases.push({ name, passed: true }) }
async function main() {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'health-knowledge-ui-'))
  await esbuild.build({ entryPoints: { component: path.join(root,'src/views/admin/AdminKnowledgeManager.vue'), helpers: path.join(root,'src/utils/knowledgeReview.ts'), foods: path.join(root,'src/views/demo/DemoFoods.vue') },
    outdir: folder, outExtension: { '.js': '.cjs' }, bundle: true, platform: 'node', format: 'cjs', logLevel: 'silent', plugins: [{ name: 'real-vue-with-api-stub', setup(build) {
      build.onResolve({ filter: /^vue$/ }, () => ({ path: require.resolve(path.join(root,'node_modules/vue')), external: true }))
      build.onResolve({ filter: /^@\/api\/knowledgeReview$/ }, () => ({ path: 'api-stub', namespace: 'test-api' }))
      build.onLoad({ filter: /.*/, namespace: 'test-api' }, () => ({ contents: 'export const knowledgeReviewApi = globalThis.__knowledgeApi;', loader: 'js' }))
      build.onResolve({ filter: /^vue-router$/ }, () => ({ path: 'router-stub', namespace: 'test-router' }))
      build.onLoad({ filter: /.*/, namespace: 'test-router' }, () => ({ contents: 'export const useRoute=()=>globalThis.__foodRoute;export const useRouter=()=>({replace:()=>{}});', loader: 'js' }))
      build.onResolve({ filter: /^@\/api\/demoFood$/ }, () => ({ path: 'food-stub', namespace: 'test-food' }))
      build.onLoad({ filter: /.*/, namespace: 'test-food' }, () => ({ contents: 'export const fetchFoodCatalog=(...args)=>globalThis.__foodApi.fetchFoodCatalog(...args);', loader: 'js' }))
      build.onResolve({ filter: /^@\// }, args => ({ path: path.join(root,'src',args.path.slice(2)) + '.ts' }))
      build.onLoad({ filter: /\.vue$/ }, args => { const { descriptor } = compiler.parse(fs.readFileSync(args.path,'utf8')); return {
        contents: compiler.compileScript(descriptor,{ id: 'knowledge-smoke', inlineTemplate: true }).content,
        loader: 'ts', resolveDir: path.dirname(args.path) } })
    }}] })
  const Component = require(path.join(folder,'component.cjs')).default
  const helpers = require(path.join(folder,'helpers.cjs'))
  await check('real render, provenance, numeric condition and HTML escaping', async () => {
    const w=mount(Component); await flushPromises(); assert.match(w.get('.knowledge-summary').text(),/8/)
    await w.findAll('.knowledge-entry')[0].trigger('click'); await flushPromises()
    assert.match(w.get('aside').text(),/尚未完成医学审核/); assert.match(w.get('aside').text(),/少于/)
    assert.equal(w.get('aside a').attributes('rel'),'noopener noreferrer'); assert.equal(w.find('img').exists(),false); w.unmount()
  })
  await check('review badges require explicit boolean confirmation', async () => {
    api.detail=async id=>({...entry(id),source_check:{publisher_page_read:'false',clinical_review_complete:'false'}})
    const w=mount(Component);await flushPromises();await w.findAll('.knowledge-entry')[0].trigger('click');await flushPromises()
    assert.match(w.get('aside').text(),/尚无来源页面核对记录/)
    assert.match(w.get('aside').text(),/尚未完成医学审核/);w.unmount()
    api.detail=async id=>entry(id)
  })
  await check('official source publisher, physical page and original-file hash render', async () => {
    api.detail=async id=>({...entry(id),publisher:'国家卫生健康委办公厅',edition:'2023',source_location:{state:'extracted_from_pdf',locations:[[12]]},source_file_sha256:'b'.repeat(64),source_landing_url:'https://www.chinanutri.cn/guide'})
    const w=mount(Component);await flushPromises();await w.findAll('.knowledge-entry')[0].trigger('click');await flushPromises()
    assert.match(w.get('aside').text(),/国家卫生健康委办公厅/);assert.match(w.get('aside').text(),/PDF第12页（物理页码）/)
    assert.match(w.get('aside').text(),/原件SHA-256/);w.unmount();api.detail=async id=>entry(id)
    assert.equal(helpers.knowledgePageLabel({state:'exact_text_located',locations:[[0]]}),'PDF页码待复核')
    assert.equal(helpers.knowledgePageLabel({state:'original_pdf_unavailable',locations:[]}), 'PDF页码待复核')
  })
  await check('local PDF source is visible without fabricating a public document URL', async () => {
    api.detail=async id=>({...entry(id),source_url:'',source_file_sha256:'c'.repeat(64),document_class:'group_standard'})
    const w=mount(Component);await flushPromises();await w.findAll('.knowledge-entry')[0].trigger('click');await flushPromises()
    assert.match(w.get('aside').text(),/原件已登记，暂无已核对公开链接/)
    assert.match(w.get('aside').text(),/团体标准/);w.unmount();api.detail=async id=>entry(id)
    let params
    api.list=async value=>{params=value;return catalog()}
    const filtered=mount(Component);await flushPromises();await filtered.findAll('select')[1].setValue('group_standard')
    await filtered.get('form').trigger('submit');await flushPromises();assert.equal(params.document_class,'group_standard');filtered.unmount()
  })
  await check('failure is visible, retry recovers and filters start at page zero', async () => {
    let first=true, last
    api.list=async params => { last=params; if(first){first=false;throw Error('资料校验失败')}return catalog() }
    const w=mount(Component);await flushPromises();assert.match(w.get('[role="alert"]').text(),/资料校验失败/)
    assert.match(w.get('.knowledge-summary').text(),/—/)
    await w.findAll('button').find(b=>b.text()==='重试').trigger('click');await flushPromises()
    await w.get('input').setValue(' 钠 ');await w.get('select').setValue('pending_review');await w.get('form').trigger('submit');await flushPromises()
    assert.deepEqual(last,{page:0,size:12,q:'钠',status:'pending_review',document_class:undefined});w.unmount()
  })
  await check('late detail cannot replace the currently selected source', async () => {
    let resolveFirst
    api.list=async()=>catalog();api.detail=id=>id==='salt'?new Promise(resolve=>{resolveFirst=resolve}):Promise.resolve(entry(id))
    const w=mount(Component);await flushPromises();await w.findAll('.knowledge-entry')[0].trigger('click')
    await w.findAll('.knowledge-entry')[1].trigger('click');await flushPromises();resolveFirst(entry('salt'));await flushPromises()
    assert.equal(w.get('aside h4').text(),'天然膳食纤维');w.unmount()
  })
  await check('unsafe source links and zero/comparison conditions', async () => {
    assert.equal(helpers.safeSourceUrl('javascript:alert(1)'),undefined)
    assert.equal(helpers.safeSourceUrl('https://user:secret@example.org/'),undefined)
    assert.equal(helpers.numericBasisRows({operator:'>=',value:0})[0].value,'至少')
    assert.equal(helpers.numericBasisRows({operator:'>=',value:0})[1].value,'0')
  })
  await check('malformed summary is reported without a rendering crash', async () => {
    api.list=async()=>({...catalog(),summary:{records:8,sources:2}})
    const w=mount(Component);await flushPromises();assert.match(w.get('[role="alert"]').text(),/数据格式异常/)
    assert.match(w.get('.knowledge-summary').text(),/—/);w.unmount()
  })
  await check('candidate count shrinking corrects page once and loads the remaining records', async () => {
    const requested=[];let shrunk=false
    api.list=async params=>{requested.push(params.page);return shrunk ? {...catalog(),page:params.page,items:params.page?[]:catalog().items} : {...catalog(),page:params.page,total:13,total_pages:2,summary:{records:13,sources:2,statuses:{pending_review:13}}}}
    const w=mount(Component);await flushPromises();shrunk=true
    await w.findAll('button').find(b=>b.text()==='下一页').trigger('click');await flushPromises()
    assert.deepEqual(requested,[0,1,0]);assert.equal(w.findAll('.knowledge-entry').length,2)
    assert.match(w.get('.knowledge-pages').text(),/1 \/ 1/);w.unmount()
  })
  await check('durable improvement report is shown and failure stays visible', async () => {
    api.list=async()=>({...catalog(),improvement:{available:true,last_run:{id:'run',status:'failed',started_at:'2026-10-24'},last_completed_report:{cases:19,retrieval_gaps:1,awaiting_evidence_review:18},generation_signals:2}})
    const w=mount(Component);await flushPromises();const text=w.get('[aria-label="知识改进任务"]').text()
    assert.match(text,/失败/);assert.match(text,/19 个案例/);assert.match(text,/检索缺口 1 个/);assert.match(text,/待证据审核 18 个/);w.unmount()
  })
  await check('food refresh failure clears stale counts and retry restores data', async () => {
    globalThis.__foodRoute={query:{},fullPath:'/demo/foods'}
    let fail=false
    globalThis.__foodApi={fetchFoodCatalog:async()=>{if(fail)throw Error('食物服务中断');return {
      items:[{foodId:8,foodName:'真实食物',foodCategory:'奶类',calorie:null}],categories:['奶类'],total:25,totalPages:2,page:0}}}
    const Foods=require(path.join(folder,'foods.cjs')).default
    const w=mount(Foods);await flushPromises();assert.match(w.get('[role="status"]').text(),/共 25 条/)
    fail=true;await w.get('form').trigger('submit');await flushPromises()
    assert.match(w.get('[role="alert"]').text(),/食物服务中断/)
    assert.equal(w.get('[role="status"]').text(),'食物数量暂不可用');assert.equal(w.findAll('.card').length,0)
    fail=false;await w.get('[role="alert"] button').trigger('click');await flushPromises()
    assert.match(w.get('[role="status"]').text(),/共 25 条/);w.unmount()
  })
  const report={ runner:'Node assert + actual Vue SFC compiler + Vue Test Utils + happy-dom; API stubbed', cases, passed:cases.length, browser_visual_checked:false }
  const reportPath=path.resolve(root,'../../logs/knowledge-ui-smoke-20261024.json')
  fs.writeFileSync(reportPath,JSON.stringify(report,null,2));console.log(JSON.stringify(report))
}
main().catch(error=>{ console.error(error);process.exitCode=1 })
