import { html, useEffect, useRef, useState } from './vendor/htm-preact.js';
import * as api from './api.js';
import { Icon, TagInput, copy, fmtDate, fmtSize, refreshShared } from './components.js';
import { confirm, fail, isInboxTag, set, state, toast, useStore } from './store.js';

export const changed = (ids) => window.dispatchEvent(new CustomEvent('mh:changed', { detail: { ids } }));
export async function undo(operation) {
  try {
    const result = await api.action('undo', { operation });
    toast(result.message);
    changed([]);
    await refreshShared();
  } catch (error) { fail(error); }
}

function typing(target) { return target && (target.closest?.('input,textarea,select,[contenteditable=true]')); }

const STYLES = [['white', '白字黑边'], ['black', '黑字白边'], ['yellow', '黄字黑边']];
const DEFAULT_BOX = [0.05, 0.72, 0.9, 0.25];

/** Draw the text box of a caption template on the picture and preview it. */
function TemplateEditor({ id, data, onSaved }) {
  const [box, setBox] = useState(data.template?.box || DEFAULT_BOX);
  const [style, setStyle] = useState(data.template?.style || 'white');
  const [sample, setSample] = useState('今天也不想上班');
  const [preview, setPreview] = useState('');
  const [start, setStart] = useState(null);
  const stage = useRef(null);
  const point = (event) => {
    const rect = stage.current.getBoundingClientRect();
    const clamp = (value) => Math.min(1, Math.max(0, value));
    return [clamp((event.clientX - rect.left) / rect.width), clamp((event.clientY - rect.top) / rect.height)];
  };
  const down = (event) => { event.preventDefault(); event.currentTarget.setPointerCapture(event.pointerId); const p = point(event); setStart(p); setBox([p[0], p[1], 0, 0]); };
  const moveTo = (event) => {
    if (!start) return;
    const p = point(event);
    setBox([Math.min(start[0], p[0]), Math.min(start[1], p[1]), Math.abs(p[0] - start[0]), Math.abs(p[1] - start[1])]);
  };
  const up = () => { setStart(null); if (box[2] < 0.05 || box[3] < 0.05) setBox(DEFAULT_BOX); };
  const show = async () => setPreview((await api.post('caption_preview', { id, text: sample, box, style })).preview);
  const save = async () => { toast((await api.action('template_set', { ids: [id], box, style })).message); onSaved(); };
  const remove = async () => { toast((await api.action('template_remove', { ids: [id] })).message); onSaved(); };
  return html`<div class="template-editor">
    <p class="muted">在图上拖出写字的区域。群里发「配字 标签 文字」时，会优先用设成模板的图。</p>
    <div class="template-stage" ref=${stage} onPointerDown=${down} onPointerMove=${moveTo} onPointerUp=${up}>
      <img src=${data.preview} alt="" draggable="false" />
      <i class="template-box" style=${'left:' + box[0] * 100 + '%;top:' + box[1] * 100 + '%;width:' + box[2] * 100 + '%;height:' + box[3] * 100 + '%'}></i>
    </div>
    <div class="row">
      <select value=${style} aria-label="文字样式" onChange=${(e) => setStyle(e.currentTarget.value)}>${STYLES.map(([key, label]) => html`<option key=${key} value=${key}>${label}</option>`)}</select>
      <input class="grow" value=${sample} maxlength="80" aria-label="预览文字" onInput=${(e) => setSample(e.currentTarget.value)} />
      <button onClick=${() => show().catch(fail)}>预览</button>
    </div>
    ${preview ? html`<img class="template-preview" src=${preview} alt="配字预览" />` : null}
    <div class="row"><button class="primary" onClick=${() => save().catch(fail)}>${data.template ? '保存模板' : '设为配字模板'}</button>
      ${data.template ? html`<button class="ghost danger" onClick=${() => remove().catch(fail)}>取消模板</button>` : null}</div>
  </div>`;
}

function PackPicker({ id, data, onChanged }) {
  const packs = useStore((s) => s.packs);
  const [choice, setChoice] = useState('');
  const mine = data.packs || [];
  const others = packs.filter((p) => !mine.some((m) => m.id === p.id));
  const add = async () => { toast((await api.post('pack_action', { action: 'add', id: Number(choice), ids: [id] })).message); setChoice(''); onChanged(); };
  const remove = async (pack) => { toast((await api.post('pack_action', { action: 'remove', id: pack.id, ids: [id] })).message); onChanged(); };
  return html`<div class="rec"><span class="label">图包</span>
    ${mine.map((p) => html`<span class="chip" key=${p.id} title=${p.manual ? '' : '符合图包的自动收录条件'}>${p.name}${p.manual ? html`<button aria-label=${'移出 ' + p.name} onClick=${() => remove(p).catch(fail)}>×</button>` : null}</span>`)}
    ${others.length ? html`<select class="mini-select" value=${choice} aria-label="加入图包" onChange=${(e) => setChoice(e.currentTarget.value)}>
      <option value="">加入图包…</option>${others.map((p) => html`<option key=${p.id} value=${p.id}>${p.name}</option>`)}</select>
      ${choice ? html`<button class="link" onClick=${() => add().catch(fail)}>加入</button>` : null}` : mine.length ? null : html`<span class="muted">还没有图包</span>`}
  </div>`;
}

export function Detail() {
  const id = useStore((s) => s.detail);
  const list = useStore((s) => s.detailList);
  const ai = useStore((s) => s.aiEnabled);
  const scopeMode = useStore((s) => s.scopeMode);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [tags, setTags] = useState([]);
  const [dirty, setDirty] = useState(false);
  const [rec, setRec] = useState([]);
  const [aiText, setAiText] = useState('');
  const [busy, setBusy] = useState(false);
  const [templating, setTemplating] = useState(false);
  const input = useRef(null);
  const live = useRef({});
  live.current = { id, dirty, tags, data };

  useEffect(() => {
    if (!id) return;
    let alive = true;
    setData(null); setError(''); setRec([]); setAiText(''); setDirty(false); setTemplating(false);
    api.detail(id).then((d) => { if (alive) { setData(d); setTags(d.tags); } }).catch((e) => alive && setError(e.message));
    api.get('recommend/' + id).then((r) => alive && setRec(r.tags)).catch(() => {});
    return () => { alive = false; };
  }, [id]);

  const save = async (quiet = false, pending = '') => {
    const { id: current, tags: chosen, data: info } = live.current;
    if (!current || !info || info.deleted) return;
    // Text still in the input (Ctrl+Enter) has not reached state yet; include it.
    let final = [...new Set([...chosen, ...String(pending || '').split(/[\s,，、;；]+/).filter(Boolean)])];
    if (final.some((t) => !isInboxTag(t))) final = final.filter((t) => !isInboxTag(t));
    const result = await api.action('replace', { ids: [current], tags: final.join(' ') });
    setDirty(false); setTags(final);
    const fresh = await api.detail(current, true);
    if (live.current.id === current) setData(fresh);
    changed([current]);
    refreshShared().catch(() => {});
    if (!quiet) toast('图片 #' + current + ' 的标签已保存', 'ok', result.undo);
  };
  const move = async (step) => {
    const index = list.indexOf(id);
    const next = list[index + step];
    if (next === undefined) return toast(step > 0 ? '已经是最后一张了' : '已经是第一张了', 'info');
    if (live.current.dirty) await save(true).catch(fail);
    set({ detail: next });
  };
  const close = async () => { if (live.current.dirty) await save(true).catch(fail); set({ detail: null }); };
  const recycle = async () => {
    const restore = Boolean(data.deleted);
    if (!restore && !(await confirm('移入回收站', '把图片 #' + id + ' 移入回收站？之后可以恢复。', '移入回收站'))) return;
    const result = await api.action(restore ? 'restore' : 'delete', { ids: [id] });
    toast(result.message, 'ok', result.undo);
    changed([id]); refreshShared().catch(() => {});
    const index = list.indexOf(id);
    const next = list[index + 1] ?? list[index - 1];
    set({ detail: next ?? null, detailList: list.filter((x) => x !== id) });
  };
  const judge = async (approve) => {
    const result = await api.action(approve ? 'approve' : 'reject', { ids: [id] });
    toast(result.message, 'ok', result.undo);
    const fresh = await api.detail(id, true);
    if (live.current.id === id) setData(fresh);
    changed([id]); refreshShared().catch(() => {});
  };
  const reload = async () => {
    const fresh = await api.detail(id, true);
    if (live.current.id === id) setData(fresh);
    changed([id]); refreshShared().catch(() => {});
  };
  const share = async () => {
    const result = await api.action(data.shared ? 'unshare' : 'share', { ids: [id] });
    toast(result.message, 'ok', result.undo);
    await reload();
  };
  const block = async () => {
    if (!(await confirm('拉黑这张图', '拉黑后图片移入回收站，以后有人再发这张图或它的近似图，也不会被收录。可以在「体检」里移出黑名单。', '拉黑'))) return;
    const result = await api.action('block', { ids: [id] });
    toast(result.message, 'ok', result.undo);
    changed([id]); refreshShared().catch(() => {});
    const index = list.indexOf(id);
    const next = list[index + 1] ?? list[index - 1];
    set({ detail: next ?? null, detailList: list.filter((x) => x !== id) });
  };
  const describe = async () => {
    setBusy(true); setAiText('正在识别，最长约 45 秒…');
    try { const r = await api.action('describe', { ids: [id] }); setAiText(r.caption + (r.ocr ? '\n图中文字：' + r.ocr : '')); setRec(r.tags.map((tag) => ({ tag, reason: 'AI 建议' })).concat(rec)); }
    catch (e) { setAiText(e.message); } finally { setBusy(false); }
  };
  const toggle = (tag) => { setTags(tags.includes(tag) ? tags.filter((t) => t !== tag) : [...tags, tag]); setDirty(true); };

  useEffect(() => {
    if (!id) return undefined;
    const handler = (event) => {
      if (state.palette || state.confirm || document.querySelector('.triage')) return;
      if (event.key === 'Escape') { event.preventDefault(); close().catch(fail); return; }
      if (typing(event.target)) return;
      if (event.key === 'ArrowRight') { event.preventDefault(); move(1).catch(fail); }
      else if (event.key === 'ArrowLeft') { event.preventDefault(); move(-1).catch(fail); }
      else if (event.key === 't' || event.key === 'e') { event.preventDefault(); input.current?.focus(); }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [id, list]);

  if (!id) return null;
  const deleted = Boolean(data?.deleted);
  return html`<aside class="drawer" aria-label="图片详情">
    <header class="drawer-head">
      <strong>${'#' + id}</strong>
      ${data ? html`<span class="pill">${data.origin}</span>` : null}
      ${data?.auto ? html`<span class="pill">自动收集</span>` : null}
      <span class="grow"></span>
      <button class="icon-button" title="上一张 ←" onClick=${() => move(-1).catch(fail)}><${Icon} name="left" /></button>
      <button class="icon-button" title="下一张 →" onClick=${() => move(1).catch(fail)}><${Icon} name="right" /></button>
      <button class="icon-button" title="关闭 Esc" onClick=${() => close()}><${Icon} name="close" /></button>
    </header>
    <div class="drawer-preview">${error ? html`<span class="muted">${error}</span>` : data ? html`<img src=${data.preview} alt=${'图片 ' + id} />` : html`<span class="skeleton"></span>`}</div>
    ${data ? html`<p class="meta">${data.width} × ${data.height} · ${fmtSize(data.bytes)} · ${data.animated ? '动图' : '静态图'} · 收集于 ${fmtDate(data.created)} · 已发送 ${data.sent} 次</p>` : null}
    ${data?.review && !deleted ? html`<div class="notice">这是群友的投稿，通过后群里才能搜到。
      <div class="row"><button class="primary" onClick=${() => judge(true).catch(fail)}>通过</button><button class="danger" onClick=${() => judge(false).catch(fail)}>不通过</button></div></div>` : null}
    ${deleted ? html`<p class="notice">这张图片在回收站里，恢复后才能修改标签。</p>` : html`
      <label class="label">标签</label>
      <${TagInput} value=${tags} inputRef=${input} onChange=${(v) => { setTags(v); setDirty(true); }} onSubmit=${({ next, pending }) => (next ? save(false, pending).then(() => move(1)) : save(false, pending)).catch(fail)} />
      ${rec.length ? html`<div class="rec"><span class="label">推荐</span>${rec.map((r) => html`<button key=${r.tag} class=${'rec-tag' + (tags.includes(r.tag) ? ' on' : '')} title=${r.reason} onClick=${() => toggle(r.tag)}>${r.tag}</button>`)}</div>` : null}
      ${data ? html`<${PackPicker} id=${id} data=${data} onChanged=${() => reload().catch(fail)} />` : null}
      <div class="row">
        <button class="primary" disabled=${!data} onClick=${() => save().catch(fail)}>保存${dirty ? ' •' : ''}</button>
        <button disabled=${!data} onClick=${() => save().then(() => move(1)).catch(fail)}>保存并下一张</button>
        ${ai ? html`<button disabled=${busy} onClick=${() => describe()}><${Icon} name="spark" /> AI 识图</button>` : null}
      </div>
      ${aiText ? html`<p class="ai-text">${aiText}</p>` : null}`}
    ${data && (data.caption || data.ocr) ? html`<p class="muted pre">${[data.caption && '描述：' + data.caption, data.ocr && '图中文字：' + data.ocr].filter(Boolean).join('\n')}</p>` : null}
    ${data && !deleted ? html`<div class="row subtle">
      <button class=${templating ? 'primary' : 'ghost'} onClick=${() => setTemplating(!templating)}>配字模板${data.template ? ' ✓' : ''}</button>
      <button class="ghost" title=${scopeMode === 'group' ? '分群图库时，共享的图每个群都能搜到' : '现在所有群共用图库，分群后才有区别'} onClick=${() => share().catch(fail)}><${Icon} name="share" /> ${data.shared ? '取消共享' : '共享给所有群'}</button>
      <button class="ghost danger" onClick=${() => block().catch(fail)}><${Icon} name="block" /> 拉黑</button>
    </div>` : null}
    ${templating && data ? html`<${TemplateEditor} key=${id} id=${id} data=${data} onSaved=${() => reload().catch(fail)} />` : null}
    <div class="row subtle">
      <button class="ghost" onClick=${() => copy('发图 ' + id).then((ok) => toast(ok ? '已复制「发图 ' + id + '」' : '复制失败', ok ? 'ok' : 'error'))}><${Icon} name="copy" /> 复制发图命令</button>
      <button class="ghost" onClick=${() => api.download('file/' + id).catch(fail)}><${Icon} name="download" /> 下载原图</button>
      <button class=${'ghost' + (deleted ? '' : ' danger')} disabled=${!data} onClick=${() => recycle().catch(fail)}>${deleted ? '恢复这张图片' : '移入回收站'}</button>
    </div>
    <p class="hint">← → 切换 · T 编辑标签 · Ctrl + Enter 保存并下一张 · Esc 关闭</p>
  </aside>`;
}
