import { html, useEffect, useState } from '../vendor/htm-preact.js';
import * as api from '../api.js';
import { Empty, Icon, TagInput, Thumb, copy, fmtAgo, refreshShared } from '../components.js';
import { changed } from '../detail.js';
import { confirm, fail, go, toast, useStore } from '../store.js';

const ROUTE = '/api/v1/plugins/extensions/astrbot_plugin_memeharbor/collect_url';

function PackForm({ pack, onDone, onCancel }) {
  const [name, setName] = useState(pack?.name || '');
  const [description, setDescription] = useState(pack?.description || '');
  const [query, setQuery] = useState(pack?.query || '');
  const submit = async (event) => {
    event.preventDefault();
    const result = await api.post('pack_action', { action: pack ? 'update' : 'create', id: pack?.id, name, description, query });
    toast(result.message);
    await refreshShared();
    onDone();
  };
  return html`<form class="pack-form" onSubmit=${(e) => submit(e).catch(fail)}>
    <label class="label">图包名<input required maxlength="24" value=${name} placeholder="例如 猫猫包，群里用「搜图 @猫猫包」" onInput=${(e) => setName(e.currentTarget.value)} /></label>
    <label class="label">简介<input maxlength="200" value=${description} placeholder="选填" onInput=${(e) => setDescription(e.currentTarget.value)} /></label>
    <label class="label">自动收录<input maxlength="200" value=${query} placeholder="选填，搜索条件，例如「猫 | 猫猫头」，符合的图自动算在包里" onInput=${(e) => setQuery(e.currentTarget.value)} /></label>
    <div class="row"><button class="primary">${pack ? '保存' : '创建图包'}</button>${onCancel ? html`<button type="button" class="ghost" onClick=${onCancel}>取消</button>` : null}</div>
  </form>`;
}

function PackCard({ pack, onDone }) {
  const [editing, setEditing] = useState(false);
  const remove = async () => {
    if (!(await confirm('删除图包', '删除图包「' + pack.name + '」？图片本身不会被删除。', '删除'))) return;
    toast((await api.post('pack_action', { action: 'delete', id: pack.id })).message);
    await refreshShared(); onDone();
  };
  const exportPack = () => api.download('pack_export/' + pack.id, {}, pack.name + '.memepack.zip').then(() => toast('图包已导出，别的表情港湾可以直接导入')).catch(fail);
  const subscribed = pack.source.startsWith('http');
  return html`<li class="pack-card card">
    <button class="pack-cover" title="浏览这个图包" onClick=${() => go('library', { q: '@' + pack.name })}>${pack.cover ? html`<${Thumb} id=${pack.cover} />` : html`<span class="muted">空</span>`}</button>
    <div class="pack-main">
      <div class="tag-name"><strong>${pack.name}</strong><span class="pill">${pack.count} 张</span>${subscribed ? html`<span class="pill" title=${pack.source}>订阅</span>` : null}</div>
      ${pack.description ? html`<p class="muted">${pack.description}</p>` : null}
      ${pack.query ? html`<p class="tag-stats">自动收录：<code>${pack.query}</code></p>` : null}
      ${editing ? html`<${PackForm} pack=${pack} onDone=${() => { setEditing(false); onDone(); }} onCancel=${() => setEditing(false)} />` : html`<div class="row">
        <button class="ghost" onClick=${() => go('library', { q: '@' + pack.name })}>浏览</button>
        <button class="ghost" onClick=${() => setEditing(true)}>编辑</button>
        <button class="ghost" onClick=${exportPack}><${Icon} name="download" /> 导出</button>
        <button class="ghost" onClick=${() => copy('图包 ' + pack.name).then((ok) => toast(ok ? '已复制「图包 ' + pack.name + '」' : '复制失败', ok ? 'ok' : 'error'))}>复制群聊命令</button>
        <button class="ghost danger" onClick=${() => remove().catch(fail)}>删除</button></div>`}
    </div>
  </li>`;
}

function Subscriptions({ list, onDone }) {
  const [url, setUrl] = useState('');
  const [review, setReview] = useState(true);
  const [busy, setBusy] = useState(0);
  const add = async (event) => {
    event.preventDefault();
    toast((await api.post('pack_action', { action: 'subscribe', url, review })).message);
    setUrl(''); onDone();
  };
  const check = async (id) => {
    setBusy(id);
    try { toast((await api.post('pack_action', { action: 'check', id })).message); changed([]); } finally { setBusy(0); onDone(); }
  };
  const remove = async (item) => {
    if (!(await confirm('取消订阅', '不再更新「' + (item.name || item.url) + '」？已经导入的图片会保留。', '取消订阅'))) return;
    toast((await api.post('pack_action', { action: 'unsubscribe', id: item.id })).message); onDone();
  };
  return html`<section class="card">
    <h2>订阅图包</h2>
    <p class="muted">填写别人发布的 .memepack.zip 下载地址，每天自动检查一次，有更新就把新图导入。</p>
    <form class="row" onSubmit=${(e) => add(e).catch(fail)}>
      <input class="grow" type="url" required value=${url} placeholder="https://example.com/cats.memepack.zip" onInput=${(e) => setUrl(e.currentTarget.value)} />
      <label class="check"><input type="checkbox" checked=${review} onChange=${(e) => setReview(e.currentTarget.checked)} /> 新图先进待审核</label>
      <button class="primary">订阅</button>
    </form>
    ${list.length ? html`<ul class="ops">${list.map((s) => html`<li key=${s.id}>
      <span><strong>${s.name || '还没下载'}</strong><br /><small>${s.url}</small><br /><small>${s.checked ? fmtAgo(s.checked) + '检查 · ' + s.status : '还没检查过'} · 累计新增 ${s.added} 张</small></span>
      <button class="link" disabled=${busy === s.id} onClick=${() => check(s.id).catch(fail)}>${busy === s.id ? '正在检查…' : '检查更新'}</button>
      <button class="link" onClick=${() => remove(s).catch(fail)}>取消订阅</button></li>`)}</ul>` : null}
  </section>`;
}

function userscript(base, key) {
  return [
    '// ==UserScript==',
    '// @name         表情港湾：Alt + 点击收图',
    '// @namespace    memeharbor',
    '// @version      1.0',
    '// @description  在任意网页按住 Alt 点击图片，把它收进表情港湾',
    '// @match        *://*/*',
    '// @grant        GM_xmlhttpRequest',
    '// @connect      *',
    '// ==/UserScript==',
    '(function () {',
    '  const ENDPOINT = ' + JSON.stringify(base.replace(/\/+$/, '') + ROUTE) + ';',
    '  const KEY = ' + JSON.stringify(key) + ';',
    '  const say = (text) => alert("表情港湾：" + text);',
    '  const send = (body) => GM_xmlhttpRequest({',
    '    method: "POST", url: ENDPOINT, data: JSON.stringify(body),',
    '    headers: { "Content-Type": "application/json", "X-API-Key": KEY },',
    '    onload: (r) => { let d = {}; try { d = JSON.parse(r.responseText); } catch (e) {} say(d.message || (d.data && d.data.message) || "HTTP " + r.status); },',
    '    onerror: () => say("连不上 AstrBot，请检查脚本里的地址"),',
    '  });',
    '  document.addEventListener("click", (event) => {',
    '    const image = event.altKey && event.target.closest && event.target.closest("img");',
    '    if (!image) return;',
    '    event.preventDefault(); event.stopPropagation();',
    '    const tags = prompt("收进表情港湾，写几个标签（空格分开，可以留空）", "");',
    '    if (tags === null) return;',
    '    const src = image.currentSrc || image.src;',
    '    if (src.startsWith("data:image/")) return send({ data: src, tags });',
    '    // Download in the browser first so sites that block outside downloads still work.',
    '    GM_xmlhttpRequest({ method: "GET", url: src, responseType: "blob",',
    '      onload: (r) => { const reader = new FileReader(); reader.onload = () => send({ data: reader.result, tags }); reader.readAsDataURL(r.response); },',
    '      onerror: () => send({ url: src, tags }) });',
    '  }, true);',
    '})();',
  ].join('\n');
}

function QuickCollect() {
  const [url, setUrl] = useState('');
  const [tags, setTags] = useState([]);
  const [base, setBase] = useState(() => { try { return new URL(document.referrer).origin; } catch { return ''; } });
  const [key, setKey] = useState('');
  const collect = async (event) => {
    event.preventDefault();
    const result = await api.post('collect_url', { url: url.trim(), tags: tags.join(' ') });
    toast(result.message); setUrl(''); changed([]); refreshShared().catch(() => {});
  };
  const script = userscript(base, key);
  return html`<section class="card">
    <h2>快速收图</h2>
    <form onSubmit=${(e) => collect(e).catch(fail)}>
      <div class="row"><input class="grow" type="url" required value=${url} placeholder="图片地址 https://…" onInput=${(e) => setUrl(e.currentTarget.value)} /><button class="primary"><${Icon} name="link" /> 收进图库</button></div>
      <div class="row"><${TagInput} compact=${true} value=${tags} onChange=${setTags} placeholder="标签，可以留空，之后在「整理」里补" /></div>
    </form>
    <p class="hint">在任何页面按 Ctrl + V 可以直接粘贴截图或图片地址，从别的网页把图片拖进来也行。</p>
    <h3>浏览器收图脚本</h3>
    <p class="muted">装上 Tampermonkey 等脚本扩展后，在任何网页按住 Alt 点击图片就能收进来。API Key 在 AstrBot 后台「设置 → OpenAPI」创建，权限勾选 plugin。这个 Key 能管理插件，只放在自己的浏览器里。</p>
    <div class="row"><input class="grow" value=${base} placeholder="AstrBot 面板地址，例如 http://192.168.1.5:6185" onInput=${(e) => setBase(e.currentTarget.value)} />
      <input class="grow" type="password" value=${key} placeholder="API Key" onInput=${(e) => setKey(e.currentTarget.value)} />
      <button disabled=${!base || !key} onClick=${() => copy(script).then((ok) => toast(ok ? '脚本已复制，到脚本扩展里新建脚本并粘贴' : '复制失败', ok ? 'ok' : 'error'))}>复制脚本</button></div>
  </section>`;
}

export function Packs() {
  const packs = useStore((s) => s.packs);
  const [subscriptions, setSubscriptions] = useState([]);
  const [creating, setCreating] = useState(false);
  const load = () => api.get('packs').then((d) => setSubscriptions(d.subscriptions)).catch(fail);
  const reload = () => { refreshShared().catch(fail); load(); };
  useEffect(reload, []);
  return html`<div class="page packs-page">
    <header class="page-head"><div><h1>图包</h1><p class="muted">把一组图收成主题包。群里发「图包 名字」浏览，「搜图 @名字 生气」在包里找，也可以在插件配置里给 AstrBot 的人格指定专属图包。导出的 .memepack.zip 拖进本页即可导入。</p></div>
      <button class="primary" onClick=${() => setCreating(!creating)}>${creating ? '收起' : '新建图包'}</button></header>
    ${creating ? html`<section class="card"><${PackForm} onDone=${() => { setCreating(false); reload(); }} /></section>` : null}
    <div class="split">
      <section>
        ${packs.length ? html`<ul class="pack-list">${packs.map((p) => html`<${PackCard} key=${p.id} pack=${p} onDone=${reload} />`)}</ul>`
          : html`<${Empty} title="还没有图包" hint="新建一个，或在图库里选中几张图，点「加入图包」。" />`}
      </section>
      <aside class="side-stack">
        <${Subscriptions} list=${subscriptions} onDone=${reload} />
        <${QuickCollect} />
      </aside>
    </div>
  </div>`;
}
