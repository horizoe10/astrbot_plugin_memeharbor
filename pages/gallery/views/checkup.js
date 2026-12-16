import { html, useEffect, useState } from '../vendor/htm-preact.js';
import * as api from '../api.js';
import { Empty, Icon, Tags, Thumb, fmtAgo, fmtSize, refreshShared } from '../components.js';
import { changed } from '../detail.js';
import { confirm, fail, set, toast, useStore } from '../store.js';

const GROUPS = [
  ['stale', '久未整理', '进了「待整理」超过 30 天还没有标签，群里搜不到。'],
  ['zombies', '没人发过', '收进来 120 天以上，一次都没被发出去过。'],
  ['blurry', '太小太糊', '分辨率很低，发出去看不清。'],
  ['screenshots', '像截图', '又长又窄或文字很多，多半是聊天截图，不太像表情。'],
  ['heavy', '体积大', '超过 2 MB，发送慢，容易超出平台限制。可以压缩原图。'],
];

function AiCard({ ai, enabled, onDone }) {
  const [busy, setBusy] = useState(false);
  const run = async (action) => {
    setBusy(true);
    try { toast((await api.post('ai', { action, count: 10 })).message); changed([]); } finally { setBusy(false); onDone(); }
  };
  const percent = ai.total ? Math.round((ai.done / ai.total) * 100) : 0;
  return html`<section class="card">
    <h2>AI 识图进度</h2>
    <div class="progress-line">已识别 ${ai.done} / ${ai.total} 张${ai.failed ? '，失败 ' + ai.failed + ' 张' : ''}<i style=${'width:' + percent + '%'}></i></div>
    <p class="muted">识别后会保存描述、图中文字和建议标签，群里可以用「搜台词」按图里的字找图。在插件配置里开启「后台识图」后会自动慢慢识别。</p>
    <div class="row">
      <button class="primary" disabled=${busy || !enabled || !ai.pending} onClick=${() => run('batch').catch(fail)}><${Icon} name="spark" /> ${busy ? '正在识别…' : '现在识别 10 张'}</button>
      ${ai.failed ? html`<button disabled=${busy} onClick=${() => run('retry').catch(fail)}>重试失败的</button>` : null}
    </div>
    ${enabled ? null : html`<p class="hint">需要先在插件配置中开启 AI，并选择支持看图的模型。</p>`}
  </section>`;
}

function Blocked({ list, onDone }) {
  const unblock = async (row) => { toast((await api.action('unblock', { block_id: row.id })).message); onDone(); };
  return html`<section class="card">
    <h2>黑名单</h2>
    <p class="muted">拉黑的图和它的近似图不会再被收进来，群里也收不了。</p>
    ${list.length ? html`<div class="mini-grid">${list.map((row) => html`<div key=${row.id} class="mini">
      <div class="thumb">${row.thumbnail ? html`<img src=${row.thumbnail} alt="" />` : null}</div>
      <small>${fmtAgo(row.at)}${row.reason ? ' · ' + row.reason : ''}</small>
      <button class="link" onClick=${() => unblock(row).catch(fail)}>移出</button></div>`)}</div>` : html`<p class="muted">还没有拉黑过图片。</p>`}
  </section>`;
}

export function Checkup() {
  const aiEnabled = useStore((s) => s.aiEnabled);
  const [data, setData] = useState(null);
  const [group, setGroup] = useState('stale');
  const [selected, setSelected] = useState(() => new Set());
  const load = () => api.get('health').then(setData).catch(fail);
  useEffect(() => { load(); }, []);
  useEffect(() => setSelected(new Set()), [group]);
  if (!data) return html`<div class="page"><div class="skeleton block"></div></div>`;
  const items = data.groups[group] || [];
  const ids = [...selected];
  const toggle = (id) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id); else next.add(id);
    setSelected(next);
  };
  const act = async (name) => {
    if (name === 'block' && !(await confirm('拉黑图片', '拉黑所选的 ' + ids.length + ' 张？它们会移入回收站，以后再有人发也不会被收录。', '拉黑'))) return;
    if (name === 'slim' && !(await confirm('压缩原图', '把所选的 ' + ids.length + ' 张原图压缩到 2 MB 以内（动图保持动图）。原图会被替换，不能撤销。', '压缩'))) return;
    if (name === 'delete' && !(await confirm('移入回收站', '把所选的 ' + ids.length + ' 张移入回收站？之后可以恢复。', '移入回收站'))) return;
    const result = await api.action(name, { ids });
    toast(result.message, 'ok', result.undo);
    setSelected(new Set()); changed([]); refreshShared().catch(() => {}); load();
  };
  const info = GROUPS.find(([key]) => key === group);
  return html`<div class="page checkup">
    <header class="page-head"><div><h1>图库体检</h1><p class="muted">找出值得再看一眼的图：没整理的、没人用的、太糊的、太大的。处理前可以点开大图确认。</p></div></header>
    <div class="split">
      <section>
        <div class="tabs">${GROUPS.map(([key, label]) => html`<button key=${key} class=${'tab' + (group === key ? ' on' : '')} onClick=${() => setGroup(key)}>${label}<small>${data.counts[key]}</small></button>`)}</div>
        <p class="muted checkup-note">${info[2]}</p>
        ${items.length ? html`<div class="similar-items">${items.map((item) => html`<button key=${item.id} class=${'similar-item' + (selected.has(item.id) ? ' keep' : '')} onClick=${() => toggle(item.id)} onDblClick=${() => set({ detail: item.id, detailList: items.map((i) => i.id) })}>
          <${Thumb} id=${item.id} />
          <span class="similar-meta">#${item.id} · ${item.width}×${item.height} · ${fmtSize(item.bytes)}</span>
          <span class="similar-tags"><${Tags} tags=${item.tags} limit=${3} /></span></button>`)}</div>`
          : html`<${Empty} title="这一项没有问题" />`}
        ${ids.length ? html`<div class="batchbar" role="region" aria-label="批量操作">
          <strong>已选 ${ids.length} 张</strong>
          <button class="link" onClick=${() => setSelected(new Set(items.map((i) => i.id)))}>全选这一项</button>
          ${group === 'heavy' ? html`<button class="primary" onClick=${() => act('slim').catch(fail)}>压缩原图</button>` : null}
          <button class="danger" onClick=${() => act('delete').catch(fail)}>移入回收站</button>
          <button class="danger" onClick=${() => act('block').catch(fail)}><${Icon} name="block" /> 拉黑</button>
          <button class="ghost" onClick=${() => setSelected(new Set())}>取消选择</button>
        </div>` : null}
      </section>
      <aside class="side-stack">
        <${AiCard} ai=${data.ai} enabled=${aiEnabled} onDone=${load} />
        <${Blocked} list=${data.blocked} onDone=${load} />
      </aside>
    </div>
  </div>`;
}
