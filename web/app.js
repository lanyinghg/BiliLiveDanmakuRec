/* BiliLiveDanmakuRec：仿原站结构，hash 路由，无框架依赖 */
'use strict';

/* 最早期的启动错误兜底：脚本在模块顶层抛错时，后面的 window 监听代码不会执行；
   这里先把错误存下来，并在 DOM 就绪后立刻显示到主内容区，避免页面停在「加载中…」没有任何提示。 */
window.__DK_BOOT_ERROR = '';
window.addEventListener('error', function(e){
  var msg = (e && (e.message || (e.error && e.error.message))) || '';
  if(msg && !window.__DK_BOOT_ERROR){ window.__DK_BOOT_ERROR = msg; __dkPaintBootError(); }
});
window.addEventListener('unhandledrejection', function(e){
  var r = e && e.reason, msg = (r && (r.message || r)) || '';
  if(msg && !window.__DK_BOOT_ERROR){ window.__DK_BOOT_ERROR = String(msg); __dkPaintBootError(); }
});
function __dkPaintBootError(){
  try{
    if(!window.__DK_BOOT_ERROR) return;
    var m = document.querySelector('main');
    if(!m) return;
    var first = m.firstChild;
    if(first && (first.textContent || '').indexOf('加载中') < 0) return;   // 页面已正常渲染过
    m.innerHTML = '';
    var d = document.createElement('div');
    d.className = 'flex flex-col items-center justify-center gap-2 rounded-xl border border-[var(--destructive)]/40 bg-card/40 py-16 text-sm text-muted-foreground';
    d.textContent = '页面启动出错：' + window.__DK_BOOT_ERROR;
    m.appendChild(d);
  }catch(e){}
}
if(document.readyState === 'loading'){
  document.addEventListener('DOMContentLoaded', __dkPaintBootError);
}else{
  __dkPaintBootError();
}

let app = document.querySelector('main');
const appRoot = app;
const topstat = document.getElementById('topstat');
const footstat = document.getElementById('footstat');
const nav = document.getElementById('nav');

const TYPE_COLOR = {0:'var(--info)',1:'var(--chart-3)',2:'var(--chart-5)',3:'var(--destructive)',
                    4:'var(--muted-foreground)',5:'var(--chart-1)',14:'#ff5c8a'};
const TYPE_NAME = {0:'弹幕',1:'礼物',2:'舰长',3:'醒目留言',4:'进场',5:'表情',6:'分享',
                   7:'暂停',8:'继续',9:'标题',10:'分区',11:'开始录制',12:'中断',13:'结束',14:'红包'};

/* ---------- 主题（深色 / 浅色） ----------
   原站的 :root 是浅色变量，.dark 覆盖成深色；这里只切 html 上的 class。 */
const THEME_KEY = 'dk-theme2';   // 换过主题配色，旧键一次性作废，默认回到浅色
const themeBtn = document.getElementById('themeBtn');

function currentTheme(){
  return document.documentElement.classList.contains('dark') ? 'dark' : 'light';
}
function applyTheme(t, save){
  const dark = t === 'dark';
  document.documentElement.classList.toggle('dark', dark);
  document.documentElement.dataset.theme = t;
  if(themeBtn){
    themeBtn.title = dark ? '切换到浅色模式' : '切换到深色模式';
    themeBtn.setAttribute('aria-label', themeBtn.title);
    themeBtn.setAttribute('aria-pressed', String(dark));
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if(meta) meta.content = dark ? '#121620' : '#f5f7fb';
  if(save){ try{ localStorage.setItem(THEME_KEY, t); }catch(e){} }
}
function toggleTheme(){
  applyTheme(currentTheme() === 'dark' ? 'light' : 'dark', true);
  // 网址里带了 ?theme= 的话去掉，否则刷新后又被它覆盖回去
  try{
    const u = new URL(location.href);
    if(u.searchParams.has('theme')){
      u.searchParams.delete('theme');
      history.replaceState(null, '', u.pathname + (u.search || '') + u.hash);
    }
  }catch(e){}
}
if(themeBtn) themeBtn.addEventListener('click', toggleTheme);
applyTheme(currentTheme(), false);

/* ---------- 小工具 ---------- */
const fmtN = n => (n == null ? '' : Number(n).toLocaleString('zh-CN'));
const wan = n => { n = Number(n || 0); return n >= 10000 ? (n/10000).toFixed(n>=1e6?0:1)+'万' : fmtN(n); };
const money = v => { v = Number(v || 0); return v >= 10000 ? '¥'+(v/10000).toFixed(1)+'万' : '¥'+v.toFixed(v<10?2:0); };
const fmtDate = ms => ms ? new Date(ms).toLocaleDateString('zh-CN') : '';
const fmtTime = ms => ms ? new Date(ms).toLocaleTimeString('zh-CN', {hour12:false}) : '';
const fmtDT = ms => ms ? `${fmtDate(ms)} ${fmtTime(ms)}` : '';
/* 紧凑时间：与基准日（默认今天）同天只显示 HH:MM:SS，否则显示月/日 HH:MM:SS。
   用于弹幕行的时间列——完整日期在那种窄列里会把一行折成两行，空间利用率很差。 */
function fmtShort(ms, baseMs){
  if(!ms) return '';
  const d = new Date(ms), b = baseMs != null ? new Date(baseMs) : new Date();
  const same = d.getFullYear() === b.getFullYear() && d.getMonth() === b.getMonth() && d.getDate() === b.getDate();
  const t = fmtTime(ms);
  if(same) return t;
  return `${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')} ${t}`;
}
function durStr(a, b){
  if(!a || !b) return '';
  let m = Math.round((b-a)/60000);
  const h = Math.floor(m/60); m %= 60;
  return (h ? h+':'+String(m).padStart(2,'0') : m+'分');
}
function el(tag, cls, text){
  const n = document.createElement(tag);
  if(cls) n.className = cls;
  if(text !== undefined) n.textContent = text;
  return n;
}
function a(href, cls, text){
  const n = el('a', cls, text);
  n.href = href;
  return n;
}
function clear(node){ while(node.firstChild) node.removeChild(node.firstChild); }

/* 遮罩按「按下 + 松开都在遮罩空白处」才算点击关闭。
   直接 mask.onclick 有个坑：在弹窗里按住鼠标（如拖选文字、日期控件）拖到窗口外面松开，
   浏览器仍会派发 click，target 是遮罩 → 弹窗被意外关掉、输入全丢（2026-12-17）。 */
function dismissOnMaskClick(mask, close){
  let down = false;
  mask.addEventListener('mousedown', e=>{ down = (e.target === mask); });
  mask.addEventListener('click', e=>{ if(down && e.target === mask) close(); down = false; });
}

/* ---------- 页面视图缓存（keep-alive）----------
   每次切页 route() 不再清空 <main>，而是把当前页面的 DOM 原样收进缓存、切回来直接放出来，
   这样加载更多的列表、筛选/搜索条件、滚动位置、输入框内容都不会丢。 */
const VIEW_CACHE = new Map();   // routeKey -> { node, scroll }
let CUR_VIEW_KEY = null;

function viewKeyOf(path, qs){
  // 只有带查询参数的页面（搜索 / 对比 / 补档 / 回放）才需要把参数算进 key；
  // 其余页面（含子页面）直接用 path，保证「切走再切回原地址」能命中同一份视图。
  return qs && qs.toString() ? path + '?' + qs.toString() : path;
}

const RL_REFS_STASH = new Map();   // 视图保活：切换时暂存 RL_REFS，切回来再用

function stashLiveRefs(key){
  if(RL_REFS) RL_REFS_STASH.set(key, RL_REFS);
}

function loadRecLiveTick(){
  if(!RL_REFS || !document.body.contains(RL_REFS.head)){ clearRecLiveTimer(); return; }
  loadRecLive().catch(()=>{});
}

function swapView(key){
  app = appRoot;                      // 始终从根容器出发（上一步可能把 app 指到了某个视图里）
  const cur = app.firstChild;
  if(CUR_VIEW_KEY && cur && cur.classList && cur.classList.contains('view-pane')){
    VIEW_CACHE.set(CUR_VIEW_KEY, { node: cur, scroll: window.scrollY || 0 });
    stashLiveRefs(CUR_VIEW_KEY);
    app.removeChild(cur);
  }
  // 首屏占位：index.html 里 <main> 预置了「加载中…」占位，它不是 view-pane，也没被 CUR_VIEW_KEY 管到。
  // 若不清掉，它会一直留在 <main> 里、显示在页面顶部，看起来永远「加载中…」。
  if(!CUR_VIEW_KEY){
    let n = app.firstChild;
    while(n){
      const next = n.nextSibling;
      if(!(n.classList && n.classList.contains('view-pane'))) app.removeChild(n);
      n = next;
    }
  }
  CUR_VIEW_KEY = key;
  const hit = VIEW_CACHE.get(key);
  if(hit){
    app.appendChild(hit.node);
    app = hit.node;      // 关键：缓存命中后 app 也必须指向这个 view-pane！
                         // 否则仍是 appRoot，此后页面内的重渲染（排序 / 定时器 / 切视图）
                         // 会 clear(appRoot) 把 view-pane 拆掉，之后点导航新页只能追加在后面，
                         // 看起来就是「点主页/直播/查询/盲盒没反应，要刷新」。
    // 保活恢复：视图是隐藏过而不是被销毁，重放进来的瞬间某些轮询可能自己收掉了
    // （RecLive 的可见检查、录制页的名单变化重渲染）。这里重新挂上对应的轮询。
    if(key === '/recorder'){ try{ startRecPolls(); }catch(e){} }
    else if(key.startsWith('/rec/')){ try{ RL_REFS = RL_REFS_STASH.get(key) || null;
        if(RL_REFS && !RL_TIMER) RL_TIMER = setInterval(loadRecLiveTick, 4000); }catch(e){} }
    requestAnimationFrame(()=> window.scrollTo(0, hit.scroll || 0));
    return false;        // 命中缓存，不再重新渲染
  }
  const pane = el('div', 'view-pane');
  pane.style.display = 'contents';   // 不影响原有布局：子元素仍直接参与 <main> 的 flex 布局
  app.appendChild(pane);
  app = pane;            // 各页面里的 clear(app) / app.appendChild(...) 都落在当前视图里
  return true;           // 需要渲染
}

/* Windows 路径归一：正斜杠→反斜杠，压掉重复分隔符。
   浏览器在把带反斜杠的字符串塞进 location / 某些控件时会改写成 /，于是 D://x 变 D://x。 */
function normPath(p){
  if(!p) return p;
  return String(p).trim().replace(/[\/]+/g, '\\').replace(/^\\+/, '');
}


/* B 站图床（i0.hdslb.com 等）对非白名单 Referer 一律 403。
   所以所有外链图都必须 referrerpolicy=no-referrer；
   仍失败则回退到 /api/img 服务端代理（带 B 站 Referer 取图）。 */
function biliImg(src, alt){
  const img = document.createElement('img');
  img.referrerPolicy = 'no-referrer';
  img.loading = 'lazy';
  img.decoding = 'async';
  if(alt) img.alt = alt;
  img.dataset.origin = src;
  img.onerror = ()=>{
    // 只有 B 站外链才走代理回退；本地路由失败就交给调用方处理
    if(!img.dataset.proxied && /^https?:\/\//.test(src)){
      img.dataset.proxied = '1';
      img.src = '/api/img?u=' + encodeURIComponent(src);
    }
  };
  img.src = src;
  return img;
}

/* 金额：有价显示 ¥x.xx；付费类事件（礼物/舰长/SC）但来源没记金额时显示「—」，
   避免看起来像「有的带金额、有的漏了」。 */
function priceCell(r, cls){
  if(r.price){
    return el('span', cls || 'pr', '¥' + Number(r.price).toFixed(2));
  }
  if(r.type === 1 || r.type === 2 || r.type === 3 || r.type === 14){
    const s = el('span', 'pr text-muted-foreground', '—');
    s.title = '该来源没有记录金额（免费礼物，或站点/录播姬那份缺这条的金额）';
    return s;
  }
  return el('span','pr','');
}

/* 统一的弹幕内容渲染：整条表情 → 图；文案夹表情 → 行内图；否则原文。
   后端已经把 URL 放在 r.emoji / r.emoji_map 里，前端不要再自己从 message 猜。 */
function fillMessage(box, r){
  const raw = r.message || '';
  const emUrl = r.emoji || ((raw.match(/^\[(https?:\/\/[^\]]+)\]$/) || [])[1]) || '';
  if(emUrl){
    const pic = biliImg(emUrl, '表情');
    pic.className = 'emj';
    pic.title = raw !== '[' + emUrl + ']' ? raw : '表情';
    pic.addEventListener('error', ()=>{
      if(pic.dataset.proxied){ pic.remove(); if(!box.childNodes.length) box.textContent = '[表情]'; }
    });
    box.appendChild(pic);
    return;
  }
  if(r.emoji_map && Object.keys(r.emoji_map).length){
    let last = 0;
    const re = /\[([^\[\]]{1,80})\]/g;
    let m;
    while((m = re.exec(raw))){
      if(m.index > last) box.appendChild(document.createTextNode(raw.slice(last, m.index)));
      const u = r.emoji_map[m[1]];
      if(u){
        const pic = biliImg(u, m[1]);
        pic.className = 'emj';
        pic.addEventListener('error', ()=>{
          if(pic.dataset.proxied) pic.replaceWith(document.createTextNode(m[0]));
        });
        box.appendChild(pic);
      }else{
        box.appendChild(document.createTextNode(m[0]));
      }
      last = re.lastIndex;
    }
    if(last < raw.length) box.appendChild(document.createTextNode(raw.slice(last)));
    return;
  }
  box.textContent = raw;
}
/* 表情渲染 + 关键词高亮：搜索结果里既要显示表情图（整条/行内），又要标出命中的词。
   文字段走 highlight（<mark>），表情段直接出 <img class="emj">。 */
function fillMessageHL(box, r, q){
  const raw = r.message || '';
  const emUrl = r.emoji || ((raw.match(/^\[(https?:\/\/[^\]]+)\]$/) || [])[1]) || '';
  if(emUrl){
    const pic = biliImg(emUrl, '表情');
    pic.className = 'emj';
    pic.title = raw !== '[' + emUrl + ']' ? raw : '表情';
    pic.addEventListener('error', ()=>{
      if(!pic.isConnected) return;
      if(pic.dataset.proxied){ pic.replaceWith(highlight(raw, q)); }
    });
    box.appendChild(pic);
    return;
  }
  if(r.emoji_map && Object.keys(r.emoji_map).length){
    let last = 0;
    const re = /\[([^\[\]]{1,80})\]/g;
    let m;
    while((m = re.exec(raw))){
      if(m.index > last) box.appendChild(highlight(raw.slice(last, m.index), q));
      const u = r.emoji_map[m[1]];
      if(u){
        const pic = biliImg(u, m[1]);
        pic.className = 'emj';
        pic.title = m[1];
        pic.addEventListener('error', ()=>{
          if(pic.dataset.proxied) pic.replaceWith(highlight(m[0], q));
        });
        box.appendChild(pic);
      }else{
        box.appendChild(highlight(m[0], q));
      }
      last = re.lastIndex;
    }
    if(last < raw.length) box.appendChild(highlight(raw.slice(last), q));
    return;
  }
  box.appendChild(highlight(raw, q));
}
async function postJSON(path, body){
  const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'},
                              body: JSON.stringify(body)});
  try{ return await r.json(); }catch(e){ return {ok:false, error:'HTTP ' + r.status}; }
}
async function api(path, opts){
  const r = await fetch(path, opts);
  const j = await r.json().catch(()=>({error:'返回不是 JSON'}));
  if(!r.ok && j.error) throw Object.assign(new Error(j.error), {payload:j});
  return j;
}
function emptyBox(msg){
  return el('div','flex flex-col items-center justify-center gap-2 rounded-xl border border-border/60 bg-card/20 py-16 text-sm text-muted-foreground', msg);
}
function highlight(text, q){
  if(!q) return document.createTextNode(text);
  const i = text.toLowerCase().indexOf(q.toLowerCase());
  if(i < 0) return document.createTextNode(text);
  const f = document.createDocumentFragment();
  f.appendChild(document.createTextNode(text.slice(0,i)));
  f.appendChild(el('mark', null, text.slice(i, i+q.length)));
  f.appendChild(document.createTextNode(text.slice(i+q.length)));
  return f;
}

/* ---------- 顶栏 ---------- */
async function loadStatus(){
  try{
    const s = await api('/api/status');
    if(!s.ok) return;
    clear(topstat);
    const put = (k, v) => {
      const d = el('span','flex items-center gap-1');
      d.appendChild(el('span', 'text-muted-foreground', k));
      d.appendChild(el('span','font-medium text-foreground tabular-nums', v));
      topstat.appendChild(d);
    };
    put('主播', fmtN(s.channels));
    put('场次', fmtN(s.sessions));
    put('弹幕', wan(s.danmaku));
    clear(footstat);
    const mb = s.bytes / 1048576;
    const size = mb >= 1024 ? (mb/1024).toFixed(1) + ' GB' : mb.toFixed(0) + ' MB';
    footstat.textContent = `有数据 ${fmtN(s.withData || 0)} 场 · ${size} · 索引${s.index?'已建':'未建'}`;
  }catch(e){}
}
function setNav(path){
  // 场次页 / 主播页是从首页点进去的，录制详情是从「直播」点进去的：
  // 侧栏改成常驻竖导航以后，这两种子页面也必须有个高亮项，否则看起来像「哪都没在」。
  const homeish = /^\/(live|channel|user)\//.test(path);
  const recish  = /^\/rec\//.test(path);
  [...nav.children].forEach(n=>{
    const p = n.dataset.path;
    if(!p){ n.dataset.active = '0'; return; }
    const on = p === '/'
      ? (path === '/' || path === '' || homeish)
      : (p === '/recorder' ? (path.startsWith(p) || recish) : path.startsWith(p));
    n.dataset.active = on ? '1' : '0';
  });
}

/* ---------- 通用组件 ---------- */
function seg(items, active, onPick){
  const wrap = el('div','flex items-center gap-0.5 rounded-lg border border-border/60 bg-background/50 p-0.5');
  const btns = [];
  const paint = (cur)=>{
    btns.forEach((b, i)=>{
      const on = items[i][0] === cur;
      b.style.background = on ? 'var(--primary)' : '';
      b.style.color = on ? 'var(--primary-foreground)' : '';
      b.classList.toggle('text-muted-foreground', !on);
    });
  };
  items.forEach(([k, label])=>{
    const b = el('button','h-6.5 rounded-md px-2.5 text-xs font-medium', label);
    b.onclick = ()=>{ paint(k); onPick(k); };
    btns.push(b);
    wrap.appendChild(b);
  });
  paint(active);
  return wrap;
}

/* 视图切换：有封面/无封面 · 单列/多列（每个页面各自记 localStorage） */
function viewPref(key, dft){
  const p = Object.assign({cover:false, cols:'single'}, dft || {});
  try{
    const s = JSON.parse(localStorage.getItem('dk-view-' + key) || 'null');
    if(s && typeof s === 'object'){
      if(typeof s.cover === 'boolean') p.cover = s.cover;
      if(s.cols === 'single' || s.cols === 'multi') p.cols = s.cols;
    }
  }catch(e){}
  return p;
}
function saveViewPref(key, p){
  try{ localStorage.setItem('dk-view-' + key, JSON.stringify({cover: !!p.cover, cols: p.cols})); }catch(e){}
}
function viewSwitch(key, state, onChange){
  const wrap = el('div','flex flex-wrap items-center gap-2');
  wrap.appendChild(el('span','text-[11px] text-muted-foreground','封面'));
  wrap.appendChild(seg([['on','有封面'],['off','无封面']], state.cover ? 'on' : 'off', v=>{
    state.cover = (v === 'on'); saveViewPref(key, state); onChange();
  }));
  wrap.appendChild(el('span','text-[11px] text-muted-foreground','布局'));
  wrap.appendChild(seg([['single','单列'],['multi','多列']], state.cols === 'multi' ? 'multi' : 'single', v=>{
    state.cols = (v === 'multi') ? 'multi' : 'single'; saveViewPref(key, state); onChange();
  }));
  return wrap;
}

function statBlock(k, v, amber){
  const d = el('div','stat' + (amber ? ' amber' : ''));
  d.appendChild(el('span','k',k));
  d.appendChild(el('span','v',v));
  return d;
}

/* ---------- 直播间列表（首页） ---------- */
const homeState = {sort:'danmaku', q:'', view: viewPref('home', {cover:true, cols:'single'}),
                   size:60, page:1, total:0};

async function pageHome(){
  const d = await api(`/api/channels?size=${homeState.size}&sort=${homeState.sort}`);
  homeState.page = 1;
  homeState.total = d.total || 0;
  clear(app);

  // 总数据量卡
  api('/api/stats').then(st=>{
    if(!st) return;
    if(document.querySelector('.homeStatsCard')) return;   // 已插入过（同页重复渲染时也不重复）
    const cards = el('div','homeStatsCard mb-3 grid grid-cols-3 gap-2.5');
    const mk = (num, label, color)=>{
      const c = el('div','rounded-xl border border-border/60 bg-card/40 p-3 text-center');
      const n = el('div','text-lg font-bold tabular-nums');
      if(color) n.style.color = color;
      n.textContent = fmtN(num || 0);
      c.appendChild(n);
      c.appendChild(el('div','mt-0.5 text-[11px] text-muted-foreground', label));
      return c;
    };
    cards.appendChild(mk(st.channels, '收录直播间'));
    cards.appendChild(mk(st.recording, '直播中', 'var(--destructive)'));
    cards.appendChild(mk(st.lives, '归档场次'));
    app.insertBefore(cards, app.firstChild);
  }).catch(()=>{});

  const bar = el('div','mb-3 flex flex-wrap items-center justify-between gap-2');

  /* ---- 添加主播 / 搜索主播 ---- */
  const left = el('div','relative flex flex-wrap items-center gap-2');
  bar.appendChild(left);

  const mkPanel = ()=>{
    const p = el('div','absolute left-0 top-full z-30 mt-1 hidden w-[330px] rounded-xl ' +
                    'border border-border/60 bg-card p-3 shadow-xl');
    return p;
  };
  const mkInp = (ph)=>{
    const i = el('input','h-8 min-w-0 flex-1 rounded-md border border-border/60 bg-background px-2 text-xs');
    i.placeholder = ph;
    i.autocomplete = 'off';
    return i;
  };

  // 添加主播
  const addBtn = el('button','h-8 rounded-lg border border-border/60 bg-card/60 px-3 text-xs ' +
                           'font-medium hover:bg-muted','＋ 添加主播');
  const addPanel = mkPanel();
  left.appendChild(addBtn);
  left.appendChild(addPanel);

  const addRow = el('div','flex items-center gap-2');
  const addUid = mkInp('填主播 UID（数字）');
  addUid.inputMode = 'numeric';
  const addFetch = el('button','h-8 shrink-0 rounded-lg border border-border/60 px-2.5 text-xs hover:bg-muted','获取');
  addRow.append(addUid, addFetch);
  const addInfo = el('div','mt-1.5 min-h-[16px] text-[11px] text-muted-foreground','');
  const addRoom = mkInp('直播间号（自动获取，可改）');
  addRoom.classList.add('mt-1.5');
  const addOk = el('button','mt-2 hidden h-8 w-full rounded-lg bg-primary text-xs font-medium ' +
                          'text-primary-foreground hover:opacity-90','加入名单');
  const addMsg = el('div','mt-1.5 min-h-[16px] text-[11px]','');
  const addTip = el('div','mt-1 text-[10px] leading-relaxed text-muted-foreground',
    '只写名单，不拉数据；之后录到/导入了这场才会出现在列表里。');
  addPanel.append(addRow, addInfo, addRoom, addOk, addMsg, addTip);

  let addReady = null;      // 获取成功后缓存 {uid, name, room_id}

  async function doResolve(){
    const uid = addUid.value.trim();
    if(!/^\d+$/.test(uid)){ addMsg.textContent = 'UID 只能是数字'; addMsg.className = 'mt-1.5 min-h-[16px] text-[11px] text-[var(--destructive)]'; addUid.focus(); return; }
    addFetch.disabled = true;
    addInfo.textContent = '正在问 B站…';
    addMsg.textContent = '';
    try{
      const r = await api('/api/channel/resolve?uid=' + uid);
      addReady = {uid: Number(uid), name: r.name || '', room_id: r.room_id || 0};
      addInfo.textContent = (r.name || '(无名)') + (r.room_id ? ' · 房间 ' + r.room_id : ' · 没有直播间');
      addRoom.value = r.room_id ? String(r.room_id) : '';   // 换 uid 就跟着换，别留着上一个人的房间号
      const loc = r.local || {};
      if(loc.name || loc.lives){
        addInfo.textContent += ` · 本地已有 ${fmtN(loc.lives || 0)} 场`;
        addOk.textContent = '已在名单里，仍然保存';
      }else{
        addOk.textContent = '加入名单';
      }
      addOk.classList.remove('hidden');
    }catch(e){
      addReady = null;
      addOk.classList.add('hidden');
      addInfo.textContent = '';
      addMsg.textContent = '查不到：' + e.message;
      addMsg.className = 'mt-1.5 min-h-[16px] text-[11px] text-[var(--destructive)]';
    }finally{
      addFetch.disabled = false;
    }
  }

  async function doAdd(){
    if(!addReady) return;
    const room = addRoom.value.trim();
    if(room && !/^\d+$/.test(room)){ addMsg.textContent = '直播间号只能是数字'; addMsg.className = 'mt-1.5 min-h-[16px] text-[11px] text-[var(--destructive)]'; addRoom.focus(); return; }
    addOk.disabled = true;
    try{
      const r = await api('/api/channels/manual', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({uid: addReady.uid, name: addReady.name, room_id: room ? Number(room) : 0})
      });
      const it = (r.items || [])[0] || {};
      addMsg.textContent = (it.created ? '已加入 ' : '已更新 ') + (it.name || addReady.uid) +
                           (it.room_id ? '（房间 ' + it.room_id + '）' : '');
      addMsg.className = 'mt-1.5 min-h-[16px] text-[11px] text-primary';
      setTimeout(()=>{
        closePanels();
        addUid.value = ''; addRoom.value = ''; addInfo.textContent = '';
        addOk.classList.add('hidden'); addMsg.textContent = ''; addReady = null;
        pageHome();
      }, 800);
    }catch(e){
      addMsg.textContent = '保存失败：' + e.message;
      addMsg.className = 'mt-1.5 min-h-[16px] text-[11px] text-[var(--destructive)]';
    }finally{
      addOk.disabled = false;
    }
  }

  // 搜索主播
  const seaBtn = el('button','h-8 rounded-lg border border-border/60 bg-card/60 px-3 text-xs ' +
                           'font-medium hover:bg-muted','搜索主播');
  const seaPanel = mkPanel();
  left.appendChild(seaBtn);
  left.appendChild(seaPanel);

  const seaInp = mkInp('主播名 / 曾用名 / UID');
  const seaBox = el('div','mt-2 overflow-auto');
  // 高度上限写在 style 上：site.css 是预编译的，`max-h-64` 这类没被扫到的类不生效，
  // 人一多面板就会一直往下长，把输入框顶出屏幕。
  seaBox.style.maxHeight = 'min(46vh, 320px)';
  seaBox.style.overflowY = 'auto';
  seaBox.style.overscrollBehavior = 'contain';
  seaPanel.append(seaInp, seaBox);
  seaPanel.style.maxWidth = 'calc(100vw - 24px)';

  let seaTimer = null;
  function drawSea(items, q){
    clear(seaBox);
    if(!items.length){
      seaBox.appendChild(el('div','py-3 text-center text-[11px] text-muted-foreground',
        q ? '没有匹配的主播' : '输入关键字开始搜索'));
      return;
    }
    items.forEach(c=>{
      const row = el('a','flex items-center gap-2 rounded px-1.5 py-1.5 hover:bg-muted');
      row.href = '#/channel/' + c.uid;
      row.onclick = ()=> closePanels();
      row.appendChild(el('span','min-w-0 flex-1 truncate text-xs', c.name || '(无名)'));
      row.appendChild(el('span','shrink-0 text-[10px] tabular-nums text-muted-foreground',
        'UID ' + c.uid + (c.n ? ' · ' + fmtN(c.n) + ' 场' : '')));
      seaBox.appendChild(row);
    });
  }

  async function doSearch(q){
    if(!q){ drawSea([], ''); return; }
    try{
      const r = await api('/api/channels?size=30&q=' + encodeURIComponent(q));
      drawSea(r.items || [], q);
    }catch(e){
      clear(seaBox);
      seaBox.appendChild(el('div','py-3 text-center text-[11px] text-[var(--destructive)]',
        '搜索失败：' + e.message));
    }
  }

  // 面板定位：按按钮在**视口**里的位置摆，用 fixed。
  // 之前是 absolute + top-full，页面一滚动面板就跟着跑到屏幕外，
  // 输入框会被顶出可视区（用户截图里就是这样）。
  function placePanel(btn, panel, box, reserve){
    const r = btn.getBoundingClientRect();
    const w = Math.min(340, Math.max(240, innerWidth - 16));
    panel.style.position = 'fixed';
    panel.style.width = w + 'px';
    panel.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px';
    panel.style.top = (r.bottom + 6) + 'px';
    panel.style.maxWidth = 'none';
    const room = innerHeight - r.bottom - 14;
    panel.style.maxHeight = Math.max(200, room) + 'px';
    panel.style.overflowY = 'auto';
    if(box){
      // 留给上面的输入框和提示行，剩下的给列表
      const rest = Math.max(160, room - (reserve || 120));
      box.style.maxHeight = rest + 'px';
    }
  }

  function closePanels(){
    addPanel.classList.add('hidden');
    seaPanel.classList.add('hidden');
  }

  addBtn.onclick = ()=>{
    const open = addPanel.classList.contains('hidden');
    closePanels();
    if(open){
      addPanel.classList.remove('hidden');
      placePanel(addBtn, addPanel, null);
      addUid.focus({preventScroll:true});
    }
  };
  seaBtn.onclick = ()=>{
    const open = seaPanel.classList.contains('hidden');
    closePanels();
    if(open){
      seaPanel.classList.remove('hidden');
      placePanel(seaBtn, seaPanel, seaBox, 96);
      seaInp.focus({preventScroll:true});
      doSearch(seaInp.value.trim());
    }
  };
  // 面板是 fixed 的，页面一滚就和按钮脱开了：干脆收起，别让它飘在半空
  const anyPanelOpen = ()=> !addPanel.classList.contains('hidden') ||
                            !seaPanel.classList.contains('hidden');
  window.addEventListener('scroll', ()=>{
    if(addPanel.isConnected && anyPanelOpen()) closePanels();
  }, {passive:true});
  window.addEventListener('resize', ()=>{
    if(addPanel.isConnected && anyPanelOpen()) closePanels();
  });
  addFetch.onclick = doResolve;
  addUid.oninput = ()=>{
    // 改了 uid 就作废上一次的查询结果，避免拿着 A 的房间号去存 B
    addReady = null;
    addOk.classList.add('hidden');
    addInfo.textContent = '';
    addMsg.textContent = '';
    addRoom.value = '';
  };
  addUid.onkeydown = e=>{ if(e.key === 'Enter'){ e.preventDefault(); doResolve(); } };
  addRoom.onkeydown = e=>{ if(e.key === 'Enter'){ e.preventDefault(); doAdd(); } };
  addOk.onclick = doAdd;
  seaInp.oninput = ()=>{
    const q = seaInp.value.trim();
    clearTimeout(seaTimer);
    seaTimer = setTimeout(()=> doSearch(q), 220);
  };
  document.addEventListener('click', e=>{
    if(!left.isConnected) return;                 // 离开首页后监听器自然失效
    if(!left.contains(e.target)) closePanels();
  });

  const right = el('div','flex flex-wrap items-center gap-2');
  right.appendChild(el('span','text-xs font-semibold uppercase tracking-wider text-muted-foreground','排序'));
  right.appendChild(seg([['danmaku','弹幕'],['sessions','场次'],['recent','最近']], homeState.sort, k=>{
    homeState.sort = k; pageHome();
  }));
  right.appendChild(viewSwitch('home', homeState.view, ()=>{ if(listEl) renderChannelList(listEl); }));
  bar.appendChild(right);
  app.appendChild(bar);

  let listEl = null;
  const list = el('div','flex flex-col gap-2.5');
  listEl = list;
  app.appendChild(list);
  renderChannelList(list, d.items || []);

  // 加载更多：默认只拉前 60 个主播，底部按页追加（按 uid 去重，后端返回总数用来判断是否加载完）
  const moreWrap = el('div','mb-4 mt-3 flex items-center justify-center gap-3');
  app.appendChild(moreWrap);
  let loadingMore = false;
  const paintMore = ()=>{
    clear(moreWrap);
    if(CH_CACHE.length >= homeState.total){
      if(homeState.total > homeState.size)
        moreWrap.appendChild(el('span','text-[11px] text-muted-foreground',
          `已显示全部 ${fmtN(CH_CACHE.length)} 个主播`));
      return;
    }
    const moreBtn = el('button',
      'flex h-8 items-center gap-1.5 rounded-lg border border-border/60 px-5 text-xs font-semibold text-muted-foreground hover:bg-muted',
      loadingMore ? '加载中…' : `加载更多（已显示 ${fmtN(CH_CACHE.length)} / ${fmtN(homeState.total)}）`);
    moreBtn.type = 'button';
    moreBtn.disabled = loadingMore;
    moreBtn.onclick = async ()=>{
      if(loadingMore) return;
      loadingMore = true; paintMore();
      try{
        const next = homeState.page + 1;
        const r = await api(`/api/channels?size=${homeState.size}&page=${next}&sort=${homeState.sort}`);
        const items = r.items || [];
        homeState.page = next;
        homeState.total = r.total || homeState.total;
        const seen = new Set(CH_CACHE.map(c=>String(c.uid)));
        let added = 0;
        items.forEach(c=>{
          if(!c || seen.has(String(c.uid))) return;
          seen.add(String(c.uid));
          CH_CACHE.push(c);
          added++;
        });
        if(!added) homeState.total = CH_CACHE.length;   // 后端没有更多了，收起按钮
        renderChannelList(listEl);
      }catch(e){
        alert('加载更多失败：' + (e.message || e));
      }finally{
        loadingMore = false; paintMore();
      }
    };
    moreWrap.appendChild(moreBtn);
  };
  paintMore();
}

let CH_CACHE = [];
function renderChannelList(list, items){
  if(items) CH_CACHE = items;
  const view = homeState.view || {cover:true, cols:'single'};
  const multi = view.cols === 'multi';
  list.className = multi ? 'view-grid' : 'flex flex-col gap-2.5';
  const q = homeState.q.toLowerCase();
  const rows = CH_CACHE.filter(c=> !q || String(c.uid).includes(q) || (c.name||'').toLowerCase().includes(q));
  clear(list);
  if(!rows.length){ list.className = 'flex flex-col gap-2.5'; list.appendChild(emptyBox('没有匹配的主播')); return; }
  rows.forEach(c=>{
    const row = el('a','group relative flex flex-col gap-3 rounded-xl border border-border/60 bg-card/40 p-3 transition-colors hover:bg-muted/40 '
      + (multi ? '' : 'sm:flex-row sm:items-center'));
    row.href = '#/channel/' + c.uid;

    // 最新一场的封面（有封面开关打开才显示），和原站主播卡片一致
    if(view.cover){
      const cov = el('div', multi ? 'cover' : 'cover sm-wide');
      if(c.cover){
        const img = biliImg(c.cover, c.latest_title || '');
        img.addEventListener('error', ()=>{
          if(img.dataset.proxied || !/^https?:\/\//.test(c.cover)){
            img.remove();
            if(!cov.querySelector('.ph')) cov.appendChild(el('div','ph','无封面'));
          }
        });
        cov.appendChild(img);
        const b = el('div','pointer-events-none absolute inset-x-1.5 bottom-1.5 flex items-center justify-between gap-2');
        b.appendChild(el('span','truncate rounded bg-black/60 px-1.5 py-0.5 text-[10px] text-zinc-300', fmtDate(c.newest)));
        cov.appendChild(b);
      }else{
        cov.appendChild(el('div','ph','无封面'));
      }
      row.appendChild(cov);
    }

    const mid = el('div','flex min-w-0 flex-1 flex-col justify-center gap-1');
    const t1 = el('div','flex min-w-0 flex-wrap items-center gap-1.5 leading-snug');
    t1.appendChild(el('span','min-w-0 truncate text-sm font-semibold text-foreground group-hover:text-primary', c.name || '(无名)'));
    t1.appendChild(el('span','inline-flex shrink-0 items-center rounded bg-amber-500/15 px-1 py-0.5 text-[10px] font-medium text-amber-600 dark:text-amber-400', 'UID ' + c.uid));
    mid.appendChild(t1);

    const t2 = el('div','flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground');
    t2.appendChild(el('span','truncate', c.latest_title || '（还没有场次）'));
    mid.appendChild(t2);

    const t3 = el('div','flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground');
    t3.appendChild(el('span', null, fmtN(c.n) + ' 场'));
    if(c.newest) t3.appendChild(el('span', null, '最近 ' + fmtDate(c.newest)));
    mid.appendChild(t3);
    row.appendChild(mid);

    const stats = el('div','flex shrink-0 flex-wrap items-center gap-3 text-right tabular-nums sm:gap-4'
      + (multi ? ' justify-between' : ''));
    stats.appendChild(statBlock('总弹幕', wan(c.dm)));
    stats.appendChild(statBlock('最近弹幕', wan(c.latest_dm)));
    stats.appendChild(statBlock('收益', c.income ? money(c.income) : '—', true));
    row.appendChild(stats);
    list.appendChild(row);
  });
}

/* ---------- 主播名单管理 ---------- */
const mgState = {q:'', sort:'recent', page:1, size:50, total:0, items:[],
                 view: viewPref('channels', {cover:false, cols:'single'})};

async function pageChannels(){
  clear(app);
  document.title = '主播管理 · BiliLiveDanmakuRec';

  app.appendChild(el('h1','mb-1 text-base font-semibold','主播管理'));
  app.appendChild(el('p','mb-3 text-xs text-muted-foreground',
    '手动加入的主播会直接写进名单，不要求已有场次；昵称和直播间号可留空。列表里没有场次的条目也能搜到。'));

  const form = el('div','mb-3 flex flex-wrap items-end gap-2 rounded-xl border border-border/60 bg-card/30 p-3');
  const mkInp = (ph, w)=>{
    const x = el('input','h-8 rounded-lg border border-border/70 bg-background/70 px-2.5 text-xs outline-none placeholder:text-muted-foreground');
    x.placeholder = ph;
    if(w) x.style.width = w;
    return x;
  };
  const uidInp = mkInp('UID（必填）','130px');
  const nameInp = mkInp('昵称（可选）','160px');
  const roomInp = mkInp('直播间号（可选）','130px');
  const addBtn = el('button','h-8 rounded-lg px-3 text-xs font-medium');
  addBtn.style.background = 'var(--primary)';
  addBtn.style.color = 'var(--primary-foreground)';
  addBtn.textContent = '加入名单';
  const msg = el('span','text-[11px] text-muted-foreground','只写名单，不拉场次接口');
  form.append(uidInp, nameInp, roomInp, addBtn, msg);
  app.appendChild(form);

  const bar = el('div','mb-2 flex flex-wrap items-center justify-between gap-2');
  const left = el('div','flex items-center gap-2');
  const qInp = mkInp('搜索昵称 / UID','180px');
  const qBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs hover:bg-muted','搜索');
  left.append(qInp, qBtn);
  bar.appendChild(left);
  const right = el('div','flex flex-wrap items-center gap-2');
  right.appendChild(el('span','text-[11px] text-muted-foreground','排序'));
  right.appendChild(seg([['recent','最近'],['sessions','场次'],['danmaku','弹幕']], mgState.sort, k=>{
    mgState.sort = k; mgState.page = 1; load();
  }));
  right.appendChild(viewSwitch('channels', mgState.view, ()=>renderItems()));
  bar.appendChild(right);
  app.appendChild(bar);

  const list = el('div','flex flex-col gap-1.5');
  const pager = el('div','mt-3 flex items-center justify-center gap-3 text-xs text-muted-foreground');
  app.append(list, pager);

  qBtn.onclick = ()=>{ mgState.q = qInp.value.trim(); mgState.page = 1; load(); };
  qInp.onkeydown = e=>{ if(e.key === 'Enter') qBtn.click(); };

  const submit = async ()=>{
    const uid = uidInp.value.trim();
    if(!/^\d+$/.test(uid)){ msg.textContent = 'UID 只能是数字'; uidInp.focus(); return; }
    const room = roomInp.value.trim();
    if(room && !/^\d+$/.test(room)){ msg.textContent = '直播间号只能是数字'; roomInp.focus(); return; }
    addBtn.disabled = true; addBtn.textContent = '加入中…';
    const r = await postJSON('/api/channels/manual', {
      uid, name: nameInp.value.trim(), room_id: room});
    addBtn.disabled = false; addBtn.textContent = '加入名单';
    if(r && r.ok){
      msg.textContent = (r.items || []).map(x=> (x.created ? '已加入 ' : '已更新 ') + (x.name || x.uid)).join('、');
      uidInp.value = ''; nameInp.value = ''; roomInp.value = '';
      load();
    }else{
      msg.textContent = '失败：' + ((r && (r.error || (r.errors || []).join(' / '))) || '未知错误');
    }
  };
  addBtn.onclick = submit;
  uidInp.onkeydown = e=>{ if(e.key === 'Enter') submit(); };

  function renderItems(){
    clear(list);
    const v = mgState.view || {cover:false, cols:'single'};
    const multi = v.cols === 'multi';
    list.className = multi ? 'view-grid narrow' : 'flex flex-col gap-2';
    if(!mgState.items.length){ list.className = 'flex flex-col gap-2'; list.appendChild(emptyBox('没有匹配的主播')); return; }
    const mkCover = (c, cls)=>{
      const cov = el('div', cls);
      if(c.cover){
        const img = biliImg(c.cover, c.latest_title || '');
        img.addEventListener('error', ()=>{
          if(img.dataset.proxied || !/^https?:\/\//.test(c.cover)){
            img.remove();
            if(!cov.querySelector('.ph')) cov.appendChild(el('div','ph','无封面'));
          }
        });
        cov.appendChild(img);
      }else{
        cov.appendChild(el('div','ph','无封面'));
      }
      return cov;
    };
    const mkDel = (c)=>{
      if(c.n) return null;
      const del = el('button','rounded border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground hover:bg-muted','移出名单');
      del.onclick = async ()=>{
        if(!window.confirm('把「' + (c.name || c.uid) + '」从主播名单移除？该主播没有场次，不会删任何数据。')) return;
        del.disabled = true;
        const r = await postJSON('/api/channels/remove', {uid:c.uid});
        if(r && r.ok){ load(); }else{ alert('失败：' + ((r && r.error) || '未知错误')); del.disabled = false; }
      };
      return del;
    };
    const tagOf = c => c.n ? '已有数据' : (c.status === 'manual' ? '手动加入' : (c.status || '名单'));
    mgState.items.forEach(c=>{
      const link = (extra)=> a('#/channel/' + c.uid,
        'min-w-0 truncate font-medium text-info hover:underline ' + extra, c.name || '(无名)');
      const del = mkDel(c);
      let row;
      if(multi){
        row = el('div','flex flex-col gap-1.5 rounded-xl border border-border/60 bg-card/30 p-3');
        if(v.cover) row.appendChild(mkCover(c, 'cover'));
        row.appendChild(link('text-sm'));
        const meta = el('div','flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground');
        meta.append(el('span',null,'UID ' + c.uid),
                   el('span',null,c.room_id ? '房间 ' + c.room_id : '无房间号'),
                   el('span',null,fmtN(c.n) + ' 场'),
                   el('span',null,tagOf(c)));
        row.appendChild(meta);
        if(del){ del.classList.add('self-start'); row.appendChild(del); }
      }else if(v.cover){
        row = el('div','flex flex-col gap-2 rounded-xl border border-border/60 bg-card/30 p-3 sm:flex-row sm:items-center');
        row.appendChild(mkCover(c, 'cover sm-wide'));
        const mid = el('div','flex min-w-0 flex-1 flex-col gap-1');
        mid.appendChild(link('text-[13px]'));
        const meta = el('div','flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground');
        meta.append(el('span',null,'UID ' + c.uid),
                   el('span',null,c.room_id ? '房间 ' + c.room_id : '无房间号'),
                   el('span',null,fmtN(c.n) + ' 场'),
                   el('span',null,tagOf(c)));
        mid.appendChild(meta);
        row.appendChild(mid);
        if(del) row.appendChild(del);
      }else{
        row = el('div','flex flex-wrap items-center gap-2 rounded-xl border border-border/60 bg-card/30 px-3 py-2');
        row.appendChild(link('flex-1 text-[13px]'));
        row.appendChild(el('span','w-24 shrink-0 text-[11px] text-muted-foreground','UID ' + c.uid));
        row.appendChild(el('span','w-20 shrink-0 text-[11px] text-muted-foreground', c.room_id ? '房间 ' + c.room_id : '无房间号'));
        row.appendChild(el('span','w-16 shrink-0 text-[11px] text-muted-foreground', fmtN(c.n) + ' 场'));
        row.appendChild(el('span','w-20 shrink-0 text-[11px] text-muted-foreground', tagOf(c)));
        if(del) row.appendChild(del);
      }
      list.appendChild(row);
    });
  }

  async function load(){
    const p = new URLSearchParams({q:mgState.q, sort:mgState.sort,
                                   page:String(mgState.page), size:String(mgState.size)});
    let d;
    try{ d = await api('/api/channels?' + p.toString()); }
    catch(e){ clear(list); list.appendChild(emptyBox('加载失败：' + e.message)); return; }
    mgState.total = d.total || 0;
    mgState.items = d.items || [];
    renderItems();
    clear(pager);
    const from = mgState.total ? (mgState.page-1)*mgState.size + 1 : 0;
    const to = Math.min(mgState.page*mgState.size, mgState.total);
    pager.appendChild(el('span',null,`${from}-${to} / ${fmtN(mgState.total)}`));
    const prev = el('button','rounded border border-border/60 px-2 py-0.5 disabled:opacity-40','上一页');
    prev.disabled = mgState.page <= 1;
    prev.onclick = ()=>{ mgState.page--; load(); };
    const next = el('button','rounded border border-border/60 px-2 py-0.5 disabled:opacity-40','下一页');
    next.disabled = to >= mgState.total;
    next.onclick = ()=>{ mgState.page++; load(); };
    pager.append(prev, next);
  }
  await load();
}

/* ---------- 频道页 ---------- */
async function pageChannel(uid){
  const d = await api('/api/channel/' + uid);
  clear(app);
  document.title = `${d.name || uid} · BiliLiveDanmakuRec`;

  const head = el('div','mb-3 flex flex-col gap-3 rounded-xl border border-border/60 bg-card/40 p-4 sm:flex-row sm:items-center');
  // 头像：先画首字占位，再异步换成 B站 头像（接口被风控时不至于卡住整个页面）
  const av = el('a','relative flex size-14 shrink-0 items-center justify-center overflow-hidden rounded-2xl border border-border/60 bg-muted text-xl font-semibold text-primary');
  av.href = 'https://space.bilibili.com/' + d.uid;
  av.target = '_blank';
  av.rel = 'noopener noreferrer';
  av.title = '在 B站 打开主播主页';
  const avPh = el('span', null, (d.name || '?').slice(0, 1));
  av.appendChild(avPh);
  head.appendChild(av);

  (function loadFace(){
    const q = '/api/avatar?uid=' + encodeURIComponent(d.uid) +
              (d.roomId ? '&room=' + encodeURIComponent(d.roomId) : '');
    api(q).then(r=>{
      if(!r || !r.face) return;
      const img = biliImg(r.face, d.name || '头像');
      img.className = 'absolute inset-0 size-full object-cover';
      let fails = 0;
      img.addEventListener('load', ()=>{ avPh.style.opacity = '0'; });
      img.addEventListener('error', ()=>{
        // biliImg 第一次失败会切到 /api/img 服务端代理；第二次还失败就撤图露出首字
        if(++fails < 2) return;
        img.remove();
        avPh.style.opacity = '1';
      });
      av.appendChild(img);
    }).catch(()=>{});
  })();
  // 页面渲染后头像才回来时，滚动位置/布局都不该跳：av 尺寸是固定的

  const info = el('div','flex min-w-0 flex-1 flex-col gap-1');
  const line1 = el('div','flex min-w-0 flex-wrap items-center gap-2');
  line1.appendChild(el('span','min-w-0 truncate text-base font-semibold text-foreground', d.name || '(无名)'));
  if(d.source === 'recorder'){
    const tg = el('span','rounded px-1.5 py-0.5 text-[10px] font-medium','录制端');
    tg.style.background = 'color-mix(in oklab, var(--chart-3) 16%, transparent)';
    tg.style.color = 'var(--chart-3)';
    line1.appendChild(tg);
  }
  // 按「不等于当前名」筛，而不是 slice(0,-1)——names 的顺序是 firstSeen，当前名不一定在末尾
  const former = (d.names || []).filter(n => n && n !== d.name);
  if(former.length){
    // 每个曾用名都是可点的小块：原站备份带过来的记录里有串号的（把别人的名字当成曾用名），
    // 以前只能手改 主播信息.json，现在点 ✕ 直接删。
    const wrap = el('span','inline-flex flex-wrap items-center gap-1 rounded bg-amber-500/10 px-1 py-0.5 text-[10px] font-medium text-amber-600 dark:text-amber-400');
    wrap.appendChild(el('span', null, '曾用名'));
    former.forEach(nm=>{
      const chip = el('button','inline-flex items-center gap-0.5 rounded px-1 py-0.5 hover:bg-amber-500/20', nm);
      const x = el('span','opacity-60','✕');
      chip.appendChild(x);
      chip.title = '点击删除这个曾用名（只摘掉这条记录，不动当前名和历史场次）';
      chip.onclick = async ()=>{
        if(!window.confirm('删除曾用名「' + nm + '」？\n只从主播列表里摘掉这条记录，当前昵称和历史场次都不受影响。')) return;
        chip.disabled = true; x.textContent = '…';
        try{
          const r = await api('/api/channel/alias/delete', {method:'POST',
            body: JSON.stringify({uid: d.uid, name: nm})});
          if(r.ok) await pageChannel(d.uid);
          else{ alert('删除失败：' + (r.error || '未知错误')); chip.disabled = false; x.textContent = '✕'; }
        }catch(e){
          alert('删除失败：' + e.message);
          chip.disabled = false; x.textContent = '✕';
        }
      };
      wrap.appendChild(chip);
    });
    line1.appendChild(wrap);
  }
  const addAlias = el('button','h-6 rounded border border-border/60 px-1.5 text-[10px] text-muted-foreground hover:bg-muted','+ 曾用名');
  addAlias.title = '给这个主播补一个曾用昵称；不会改当前名';
  addAlias.onclick = async ()=>{
    const v = window.prompt('输入要添加的曾用名：');
    if(!v || !v.trim()) return;
    addAlias.disabled = true; addAlias.textContent = '添加中…';
    try{
      const r = await api('/api/channel/alias', {method:'POST',
        body: JSON.stringify({uid: d.uid, name: v.trim()})});
      if(r.added) alert('已添加曾用名「' + r.name + '」');
      else alert(r.note || ('「' + r.name + '」已经在曾用名里了'));
      await pageChannel(d.uid);
    }catch(e){
      alert('添加失败：' + e.message);
      addAlias.disabled = false; addAlias.textContent = '+ 曾用名';
    }
  };
  line1.appendChild(addAlias);

  // 改昵称：直接改主播列表里的当前名（channels.name），列表/场次页/搜索都跟着变
  const nameless = !d.name || /^[0-9]+$/.test(d.name);
  const rename = el('button','h-6 rounded border border-border/60 px-1.5 text-[10px] text-muted-foreground hover:bg-muted',
                    nameless ? '补名字' : '改昵称');
  rename.title = '直接改主播列表里的当前昵称；场次列表、搜索结果立刻跟着变，历史场次信息不动';
  rename.onclick = async ()=>{
    const cur = nameless ? '' : (d.name || '');
    const v = window.prompt(nameless
      ? '这个主播还没有名字（现在显示的是 uid）。输入真实昵称：'
      : '输入新的主播昵称（留空取消）：\n改完列表和场次页都叫这个名，历史场次信息不动。', cur);
    if(v === null) return;
    const name = v.trim();
    if(!name || name === cur) return;
    rename.disabled = true; rename.textContent = '保存中…';
    try{
      const r = await api('/api/channel/rename', {method:'POST',
        body: JSON.stringify({uid: d.uid, name, fallback: cur, room_id: d.roomId || 0})});
      if(r.ok){
        await pageChannel(d.uid);
      }else{
        alert('改名失败：' + (r.error || '未知错误'));
        rename.disabled = false; rename.textContent = nameless ? '补名字' : '改昵称';
      }
    }catch(e){
      alert('改名失败：' + e.message);
      rename.disabled = false; rename.textContent = nameless ? '补名字' : '改昵称';
    }
  };
  line1.appendChild(rename);

  if(d.baseName && d.baseName !== d.name){
    const reset = el('button','h-6 rounded border border-border/60 px-1.5 text-[10px] text-muted-foreground hover:bg-muted','恢复原名');
    reset.title = '改回这个主播最新一场用的名字';
    reset.onclick = async ()=>{
      if(!window.confirm('恢复成「' + d.baseName + '」（最新一场用的名字）？')) return;
      reset.disabled = true; reset.textContent = '恢复中…';
      try{
        const r = await api('/api/channel/rename', {method:'POST',
          body: JSON.stringify({uid: d.uid, reset: true})});
        if(r.ok) await pageChannel(d.uid);
        else{ alert('恢复失败：' + (r.error || '未知错误')); reset.disabled = false; reset.textContent = '恢复原名'; }
      }catch(e){
        alert('恢复失败：' + e.message);
        reset.disabled = false; reset.textContent = '恢复原名';
      }
    };
    line1.appendChild(reset);
  }

  info.appendChild(line1);
  const line2 = el('div','flex flex-wrap items-center gap-3 text-xs text-muted-foreground');
  line2.appendChild(el('span', null, 'UID ' + d.uid));
  if(d.roomId) line2.appendChild(el('span', null, '房间 ' + d.roomId));
  line2.appendChild(el('span', null, `${fmtDate(d.stats.first)} ~ ${fmtDate(d.stats.last)}`));
  info.appendChild(line2);
  // 外链入口单独一行：窄屏（430px）挤在 UID 行里会被切掉，且小字不好点
  const line3 = el('div','mt-1 flex flex-wrap items-center gap-2');
  const linkBtn = (href, text, tip)=>{
    const x = el('a','inline-flex h-6 items-center gap-1 rounded border border-border/60 px-2 text-[11px] text-info hover:bg-muted');
    x.href = href; x.target = '_blank'; x.rel = 'noopener noreferrer';
    x.textContent = text; x.title = tip;
    return x;
  };
  line3.appendChild(linkBtn('https://space.bilibili.com/' + d.uid, 'B站主页 ↗',
                            'space.bilibili.com/' + d.uid));
  if(d.roomId){
    line3.appendChild(linkBtn('https://live.bilibili.com/' + d.roomId, '直播间 ↗',
                              'live.bilibili.com/' + d.roomId));
  }
  // 补历史场次：回放不在投稿列表里，只能从他的空间「系列」里翻
  const rpBtn = el('a','inline-flex h-6 items-center gap-1 rounded border border-border/60 px-2 text-[11px] text-info hover:bg-muted','回放补档 →');
  rpBtn.href = '#/replay?uid=' + d.uid;
  rpBtn.title = '拉这个主播空间「系列」里的直播回放，生成可导入的 XML';
  line3.appendChild(rpBtn);
  info.appendChild(line3);
  head.appendChild(info);

  const stats = el('div','flex shrink-0 flex-wrap items-center gap-3 tabular-nums sm:gap-4');
  stats.appendChild(statBlock('场次', fmtN(d.stats.count)));
  stats.appendChild(statBlock('总弹幕', wan(d.stats.danmaku)));
  stats.appendChild(statBlock('收益', d.stats.income ? money(d.stats.income) : '—', true));
  // 拉黑主播：一键把 uid 加进寻播黑名单，不用再去设置页手打 uid。
  // 顺手摘掉 24h 监控/优先/补位名单——常驻监控在规则层是黑名单的例外，
  // 只拉黑不摘名单会「点了没反应」。已拉黑再点一下 = 取消拉黑。
  const blackNow = !!d.black;
  const blCh = el('button','h-8 shrink-0 self-center rounded-lg border border-amber-500 px-3 text-xs font-medium text-amber-600 hover:bg-amber-500/10');
  blCh.textContent = blackNow ? '已拉黑 · 取消' : '拉黑主播';
  blCh.title = blackNow
    ? '点一下取消拉黑，之后自动寻播可以再录到他（已移出名单的不会自动加回）'
    : '加入寻播黑名单：正在录的这场立即停止，以后不再自动录制；在监控/优先/补位名单里的会一并移出';
  blCh.onclick = async ()=>{
    const name = d.name || ('uid ' + d.uid);
    if(!blackNow){
      if(!window.confirm('拉黑主播「' + name + '」？\n\n· 正在录的这场立即停止\n· 以后自动寻播不会再录到他\n· 若在 24 小时监控 / 优先录制 / 补位名单里，会一并移出\n\n已存档的历史数据不受影响。')) return;
    }else{
      if(!window.confirm('取消拉黑「' + name + '」？\n\n之后自动寻播可以再录到他；之前被移出名单的不会自动加回。')) return;
    }
    blCh.disabled = true; blCh.textContent = blackNow ? '取消中…' : '拉黑中…';
    try{
      const res = await api('/api/recorder/blacklist', {method:'POST',
        body: JSON.stringify({uid: d.uid, room_id: d.roomId || 0, remove: blackNow})});
      if(res.ok){ await pageChannel(d.uid); }   // 重绘，按钮状态跟着 black 字段变
      else{
        alert('操作失败：' + (res.error || '未知错误'));
        blCh.disabled = false; blCh.textContent = blackNow ? '已拉黑 · 取消' : '拉黑主播';
      }
    }catch(e){
      alert('操作失败：' + e.message);
      blCh.disabled = false; blCh.textContent = blackNow ? '已拉黑 · 取消' : '拉黑主播';
    }
  };
  stats.appendChild(blCh);
  // 删除主播：整频道退场（两次确认，数据移到 _backups 可恢复）
  const delCh = el('button','h-8 shrink-0 self-center rounded-lg border border-destructive/40 px-3 text-xs font-medium text-destructive hover:bg-destructive/10');
  delCh.textContent = '删除主播';
  delCh.title = '删除这个主播的全部场次和数据（两次确认；数据会移到回收目录，可手工恢复）';
  delCh.onclick = async ()=>{
    const name = d.name || ('uid ' + d.uid);
    if(!window.confirm('确认删除主播「' + name + '」？\n\n其全部 ' + fmtN(d.stats.count) + ' 个场次、所有弹幕/礼物数据会从库里和索引中移除，正在录制的场次立即停止。\n\n原始目录会移入 _backups 保存，可手工恢复。')) return;
    if(!window.confirm('第二次确认\n\n删除主播「' + name + '」？此操作会让 TA 从所有页面消失。\n\n真的删除？')) return;
    delCh.disabled = true; delCh.textContent = '删除中…';
    try{
      const res = await api('/api/channel/delete', {method:'POST', body: JSON.stringify({uid: d.uid})});
      if(res.ok){
        alert('已删除主播「' + name + '」：' + res.sessions_removed + ' 个场次，数据已移到 ' + (res.moved_dir || '回收目录'));
        location.hash = '#/';
      }else{
        alert('删除失败：' + (res.error || '未知错误'));
        delCh.disabled = false; delCh.textContent = '删除主播';
      }
    }catch(e){
      alert('删除失败：' + e.message);
      delCh.disabled = false; delCh.textContent = '删除主播';
    }
  };
  stats.appendChild(delCh);
  head.appendChild(stats);
  app.appendChild(head);

  const years = [...new Set(d.sessions.map(s => s.year).filter(Boolean))].sort().reverse();
  let curYear = '*', kw = '';
  const bar = el('div','mb-3 flex flex-wrap items-center justify-between gap-2');
  const l = el('div','flex flex-wrap items-center gap-2');
  l.appendChild(el('span','text-xs font-semibold uppercase tracking-wider text-muted-foreground','窗口'));
  l.appendChild(seg([['*','全部年份']].concat(years.map(y=>[y,y+' 年'])), '*', k=>{ curYear = k; draw(); }));
  bar.appendChild(l);

  const r = el('div','relative flex w-full max-w-xs items-center');
  const sin = el('input','h-7 w-full rounded-lg border border-border/60 bg-background/50 px-2 text-xs outline-none placeholder:text-muted-foreground');
  sin.placeholder = '筛选本页标题';
  sin.oninput = ()=>{ kw = sin.value.trim(); draw(); };
  r.appendChild(sin);

  // 合并场次：进入选择模式后点卡片是「选中」而不是「打开」
  const sel = new Set();
  let mergeOn = false;
  const mergeBtn = el('button','h-7 shrink-0 rounded-lg border border-border/60 px-2 text-xs text-muted-foreground hover:bg-muted','合并场次');
  mergeBtn.title = '把同一主播的几场合成一场（同一场被切成几段、或重复的空壳场次）';
  mergeBtn.onclick = ()=>{ mergeOn = !mergeOn; sel.clear(); draw(); };
  const tools = el('div','flex w-full items-center gap-2 sm:w-auto');
  tools.append(r, mergeBtn);
  bar.appendChild(tools);
  app.appendChild(bar);

  const panel = el('div','mb-3 hidden');
  app.appendChild(panel);

  const list = el('div','flex flex-col gap-2.5');
  app.appendChild(list);

  function draw(){
    clear(list);
    clear(panel);
    mergeBtn.textContent = mergeOn ? '退出合并' : '合并场次';
    mergeBtn.classList.toggle('border-primary', mergeOn);
    mergeBtn.classList.toggle('text-primary', mergeOn);
    mergeBtn.classList.toggle('bg-primary/10', mergeOn);
    if(mergeOn){
      panel.className = 'mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/40 bg-primary/5 px-3 py-2';
      panel.appendChild(el('div','max-w-[36rem] text-[11px] leading-relaxed text-muted-foreground',
        '点卡片选中要合并的场次（同一主播，至少 2 场）。默认并到最早开播的那场，'
        + '其余目录整场移到 _backups，事件会按类型去重（礼物连击一对一）。'));
      const right = el('div','flex items-center gap-2');
      right.appendChild(el('span','text-xs font-semibold','已选 ' + sel.size));
      const go = el('button','rounded-lg bg-primary px-3 py-1 text-xs font-medium text-primary-foreground disabled:opacity-40','合并');
      go.disabled = sel.size < 2;
      go.onclick = ()=> openMergeDialog([...sel], ()=>{ mergeOn = false; sel.clear(); draw(); });
      right.appendChild(go);
      panel.appendChild(right);
    }
    const rows = d.sessions.filter(s => (curYear === '*' || s.year === curYear) &&
                                        (!kw || (s.title||'').toLowerCase().includes(kw.toLowerCase())));
    if(!rows.length){ list.appendChild(emptyBox('这个条件下没有场次')); return; }
    rows.forEach(s=>list.appendChild(sessionCard(s, mergeOn ? {
      selected: !!s.liveId && sel.has(s.liveId),
      toggle: ()=>{
        if(!s.liveId){ alert('这场还没有站点 liveId（录制端未归档），不能合并'); return; }
        if(sel.has(s.liveId)) sel.delete(s.liveId); else sel.add(s.liveId);
        draw();
      },
    } : null)));
  }
  draw();
}

/* 场次链接：录制端的场次没有站点 live_id，走 #/rec/<liveKey> */
function liveHref(r){
  if(!r) return '#/';
  if(r.from_recorder || r.source === 'recorder') return '#/rec/' + encodeURIComponent(r.live_key || r.liveKey || '');
  return '#/live/' + (r.live_id || r.liveId || r.live_key || '');
}

function sessionCard(s, opt){
  const card = el('a','group relative flex flex-col justify-between gap-3 rounded-xl border border-border/60 bg-card/40 p-3 transition-colors hover:bg-muted/40 sm:flex-row sm:items-center');
  // 录制端的场次没有站点 live_id，用 room_serverStart 形式的 liveKey 跳到录制详情
  card.href = s.liveId ? ('#/live/' + s.liveId) : ('#/rec/' + encodeURIComponent(s.liveKey || ''));
  if(opt){
    // 合并选择模式：拦掉跳转，点一下就是选中/取消
    card.href = 'javascript:void(0)';
    card.classList.add('cursor-pointer');
    if(opt.selected) card.classList.add('ring-2','ring-primary/60','bg-primary/5');
    card.onclick = e=>{ e.preventDefault(); if(opt.toggle) opt.toggle(); };
    const box = el('div','absolute right-1.5 top-1.5 z-10 flex h-[18px] w-[18px] items-center justify-center rounded-full border text-[11px] font-bold '
      + (opt.selected ? 'border-primary bg-primary text-primary-foreground' : 'border-border bg-background/85 text-transparent'));
    box.textContent = '✓';
    card.appendChild(box);
  }

  const cov = el('div','cover sm-wide');
  if(s.cover){
    const img = biliImg(s.cover, s.title || '');
    img.addEventListener('error', ()=>{
      if(img.dataset.proxied || !/^https?:\/\//.test(s.cover)){
        img.remove();
        if(!cov.querySelector('.ph')) cov.appendChild(el('div','ph','无封面'));
      }
    });
    cov.appendChild(img);
  }else{
    cov.appendChild(el('div','ph','无封面'));
  }
  if(s.hasData === false){
    cov.appendChild(el('div','badge-nodata absolute top-1.5 left-1.5 flex h-4.5 min-w-4.5 items-center justify-center rounded-sm px-1 text-[10px] font-medium','无数据'));
  }
  const bottom = el('div','pointer-events-none absolute inset-x-1.5 bottom-1.5 flex items-center justify-between gap-2');
  if(s.start && s.stop) bottom.appendChild(el('span','truncate rounded bg-black/60 px-1.5 py-0.5 text-[10px] text-zinc-300', durStr(s.start, s.stop)));
  cov.appendChild(bottom);
  card.appendChild(cov);

  const mid = el('div','flex min-w-0 flex-1 flex-col justify-center gap-1');
  const t1 = el('div','flex min-w-0 flex-wrap items-center gap-1.5 leading-snug');
  t1.appendChild(el('span','min-w-0 truncate text-sm font-semibold text-foreground group-hover:text-primary', s.title || '(无标题)'));
  mid.appendChild(t1);

  const t2 = el('div','flex flex-wrap items-center gap-2 text-xs text-muted-foreground');
  t2.appendChild(el('span', null, fmtDT(s.start)));
  if(s.maxOnline) t2.appendChild(el('span', null, '峰值 ' + fmtN(s.maxOnline)));
  mid.appendChild(t2);
  card.appendChild(mid);

  const stats = el('div','flex shrink-0 flex-wrap items-center gap-3 text-right tabular-nums sm:gap-4');
  stats.appendChild(statBlock('弹幕', wan(s.danmakus)));
  if(s.watch) stats.appendChild(statBlock('观看', wan(s.watch)));
  stats.appendChild(statBlock('收益', s.income ? money(s.income) : '—', true));
  card.appendChild(stats);
  return card;
}

/* ---------- 场次页 ---------- */
const st = {id:null, tab:'flow', offset:0, page:0, pageSize:300, order:'desc', total:0, loading:false, types:[], kw:'', uid:'', hideEnter:true};

async function pageLive(id){
  Object.assign(st, {id, tab:'flow', offset:0, page:0, order:'desc', total:0, loading:false, types:[], kw:'', uid:'', hideEnter:true, src:'auto'});
  clear(app);
  app.appendChild(el('div','py-20 text-center text-sm text-muted-foreground','正在解码这一场…'));

  let d;
  try { d = await api('/api/live/' + id); }
  catch(e){
    clear(app);
    const m = e.payload && e.payload.meta;
    app.appendChild(emptyBox((e.message || '读取失败') + (m ? '（' + m.title + '）' : '')));
    return;
  }
  const s = d.meta;
  st.meta = {start_ts: s.start_ts || 0};
  clear(app);
  document.title = `${s.title || id} · BiliLiveDanmakuRec`;

  const head = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  const headRow = el('div','flex flex-col gap-3 sm:flex-row');
  // 封面：本地 封面.jpg 优先（离线可看），没有再 302 到 B 站图床
  const covBox = el('div','relative w-full shrink-0 self-start overflow-hidden rounded-lg border border-border/50 bg-muted/40 sm:w-56');
  covBox.style.aspectRatio = '16 / 9';
  const cov = biliImg('/api/live/' + id + '/cover', s.title || '封面');
  cov.style.cssText = 'display:block;width:100%;height:100%;object-fit:cover';
  cov.addEventListener('error', ()=>{ covBox.style.display = 'none'; });
  covBox.appendChild(cov);
  headRow.appendChild(covBox);
  const headTxt = el('div','min-w-0 flex-1');
  const titleRow = el('div','mb-2 flex items-start gap-2');
  titleRow.appendChild(el('h1','min-w-0 text-base font-semibold leading-snug text-foreground',
    s.title || '(无标题)'));
  const metaBtn = el('button','shrink-0 rounded border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground hover:bg-muted','改信息');
  metaBtn.title = '直接改 场次信息.json + events.parquet + state.db，并重建索引';
  metaBtn.onclick = ()=> openLiveMetaEditor(s, ()=> location.reload());
  titleRow.appendChild(metaBtn);
  const splitBtn = el('button','shrink-0 rounded border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground hover:bg-muted','分割');
  splitBtn.title = '从某个时间点把这一场切成两场（跨天没关的会话）';
  splitBtn.onclick = ()=> openLiveSplit(s, ()=> location.reload());
  titleRow.appendChild(splitBtn);
  const shiftBtn = el('button','shrink-0 rounded border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground hover:bg-muted','时间偏移');
  shiftBtn.title = '整场弹幕往前/往后挪（找到真实开播时间后用来校对）';
  shiftBtn.onclick = ()=> openLiveShift(s, ()=> location.reload());
  titleRow.appendChild(shiftBtn);
  const delBtn = el('button','shrink-0 rounded border border-[var(--destructive)]/40 px-2 py-0.5 text-[11px] ' +
                           'text-[var(--destructive)] hover:bg-[var(--destructive)]/10','删除');
  delBtn.title = '删掉这一场：目录移进 _backups，库和索引里移除（可搬回恢复）';
  delBtn.onclick = ()=> openLiveDelete(s, ()=>{
    location.hash = '#/channel/' + s.channel_uid;
  });
  titleRow.appendChild(delBtn);
  headTxt.appendChild(titleRow);
  headRow.appendChild(headTxt);
  head.appendChild(headRow);
  const sub = el('div','flex flex-wrap items-center gap-3 text-xs text-muted-foreground');
  sub.appendChild(a('#/channel/' + s.channel_uid, 'font-medium text-info hover:underline', s.channel_name || String(s.channel_uid)));
  sub.appendChild(el('span', null, fmtDT(s.start_ts)));
  if(s.stop_ts) sub.appendChild(el('span', null, '时长 ' + durStr(s.start_ts, s.stop_ts)));
  if(s.max_online) sub.appendChild(el('span', null, '峰值 ' + fmtN(s.max_online)));
  if(s.total_income) sub.appendChild(el('span', null, '收益 ' + money(s.total_income)));
  headTxt.appendChild(sub);

  const stats = el('div','mt-3 flex flex-wrap items-center gap-3 border-t border-border/40 pt-3 tabular-nums sm:gap-4');
  stats.appendChild(statBlock('总弹幕', wan(s.danmakus)));
  if(s.watch_count) stats.appendChild(statBlock('观看', wan(s.watch_count)));
  if(s.max_online) stats.appendChild(statBlock('高能榜', fmtN(s.max_online)));
  stats.appendChild(statBlock('收益', s.total_income ? money(s.total_income) : '—', true));
  const cnt = el('div','stat');
  cnt.appendChild(el('span','k','筛选结果'));
  const cntV = el('span','v','—');
  cnt.appendChild(cntV);
  stats.appendChild(cnt);
  head.appendChild(stats);
  app.appendChild(head);

  /* ---------- 数据来源 ----------
     这一场可能同时存在 4 种格式，读哪个直接决定你看到的内容。
     默认「自动」= parquet → json → msgpack → jsonl 依次尝试。 */
  const srcBar = el('div','mt-3 flex flex-wrap items-center gap-2 border-t border-border/40 pt-2');
  srcBar.appendChild(el('span','text-[11px] text-muted-foreground','数据来源'));
  const srcBox = el('div','flex flex-wrap items-center gap-1');
  const srcBadge = el('span','rounded px-1.5 py-0.5 text-[11px] font-semibold tabular-nums','—');
  const srcBtns = {};
  let srcTable = null;
  const SRC_OPTS = [['auto','自动'],['parquet','parquet'],['json','互动数据.json'],
                    ['msgpack','msgpack'],['extra','jsonl']];
  function syncSrc(){
    Object.entries(srcBtns).forEach(([k,b])=>{
      const on = st.src === k;
      b.style.background = on ? 'var(--muted)' : '';
      b.style.color = on ? 'var(--foreground)' : '';
      b.classList.toggle('border-primary/40', on);
    });
  }
  SRC_OPTS.forEach(([k,label])=>{
    const b = el('button','h-6 rounded-md border border-border/60 px-2 text-[11px] text-muted-foreground', label);
    b.title = k === 'extra' ? 'records.extra.jsonl(.gz)' : (k === 'auto' ? '按 parquet → json → msgpack → jsonl 顺序' : k);
    b.onclick = ()=>{ st.src = k; syncSrc(); dropTable(); reload(); };
    srcBtns[k] = b;
    srcBox.appendChild(b);
  });
  srcBar.appendChild(srcBox);
  srcBar.appendChild(srcBadge);
  const btnCmp = el('button','ml-auto h-6 rounded-md border border-border/60 px-2 text-[11px] text-muted-foreground','对比来源');
  btnCmp.title = '把这一场的所有格式各读一遍，条数和类型分布摆在一起比';
  btnCmp.onclick = ()=> toggleTable();
  srcBar.appendChild(btnCmp);

  /* ---------- 导出这一场 ----------
     格式：JSONL（与归档一致）/ CSV（Excel）/ 纯文本 / XML（录播姬兼容）/ Parquet */
  const expBox = el('div','flex items-center gap-1');
  const expSel = el('select','h-6 rounded-md border border-border/60 bg-transparent px-1 text-[11px] text-muted-foreground');
  [['生成（按当前来源，可过滤类型）', null],
   ['jsonl','JSONL'],['jsonlgz','JSONL.GZ'],['csv','CSV'],
   ['txt','纯文本'],['xml','XML'],['parquet','Parquet'],
   ['原始格式（msgpack 一律按合并数据生成）', null],
   ['orig_jsonlgz','records.extra.jsonl.gz'],['orig_msgpack','msgpack（按合并数据生成）'],
   ['orig_parquet','events.parquet']]
    .forEach(([v,t])=>{
      if(t === null){ const og=document.createElement('optgroup'); og.label=v; expSel.appendChild(og); expSel._g=og; return; }
      const o=document.createElement('option'); o.value=v; o.textContent=t;
      (expSel._g || expSel).appendChild(o);
    });
  const expBtn = el('button','h-6 rounded-md border border-border/60 px-2 text-[11px] text-muted-foreground','导出');
  expBtn.title = '下载这一场：生成格式按当前数据来源转换；原件格式直接发归档里的文件';
  expBtn.onclick = ()=>{
    const q = `/api/export/${st.id}?fmt=${expSel.value}&src=${st.src || 'auto'}`;
    window.location.href = q;
  };
  // 整场打包（场次信息 + 封面 + 多份互动数据，zip 或写文件夹）—— 去导入导出页勾选
  const packBtn = el('button','h-6 rounded-md border border-border/60 px-2 text-[11px] text-muted-foreground','打包');
  packBtn.title = '整场导出：把场次信息、封面、多种格式的互动数据打成 zip / 文件夹，收的人能整场导入';
  packBtn.onclick = ()=>{ location.hash = '#/transfer?live=' + encodeURIComponent(st.id); };
  const ddBtn = el('button','h-6 rounded-md border border-border/60 px-2 text-[11px] text-muted-foreground','去重');
  ddBtn.title = '同一毫秒、同一用户、同样内容的记录只保留一条（断流重连常造成重复）';
  ddBtn.onclick = async ()=>{
    if(!window.confirm('对这一场去重？\n\n同毫秒 + 同用户 + 同内容的记录只保留一条，\n其余删除（会重写该场的 jsonl.gz 与 parquet）。\n\n重复少的时候建议直接忽略，不改数据。')) return;
    ddBtn.disabled = true; ddBtn.textContent = '去重中…';
    try{
      const r = await api(`/api/live/${st.id}/dedupe`, {method:'POST', body:'{}'});
      ddBtn.textContent = r.removed ? `✓ 去掉 ${r.removed}` : '无重复';
      if(r.removed){
        alert(`去重完成：${r.before} → ${r.after} 条（去掉 ${r.removed}）\n\n索引会在下次重建时跟上。`);
        reload();
      }
    }catch(e){
      ddBtn.textContent = '失败'; alert('去重失败：' + (e.message || e));
    }finally{ setTimeout(()=>{ ddBtn.disabled=false; ddBtn.textContent='去重'; }, 2500); }
  };
  expBox.appendChild(expSel);
  expBox.appendChild(expBtn);
  expBox.appendChild(packBtn);
  expBox.appendChild(ddBtn);
  srcBar.appendChild(expBox);
  head.appendChild(srcBar);
  function dropTable(){ if(srcTable){ srcTable.remove(); srcTable = null; btnCmp.style.background=''; btnCmp.style.color=''; } }
  async function toggleTable(){
    if(srcTable){ dropTable(); return; }
    const box = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-3');
    box.appendChild(el('div','mb-2 text-xs font-semibold','这一场各来源的读取结果'));
    const tb = el('div','flex flex-col gap-1 text-[11px]');
    box.appendChild(tb);
    box.appendChild(el('div','mt-2 text-[11px] text-muted-foreground',
      '标红的行表示与自动来源不一致（条数或类型分布不同）→ 那个格式缺数据或转换有损'));
    head.after(box);
    srcTable = box;
    btnCmp.style.background = 'var(--muted)'; btnCmp.style.color = 'var(--foreground)';
    tb.appendChild(el('div','text-muted-foreground','读取中…（每种格式都要解一遍）'));
    try{
      const r = await api('/api/live/' + id + '/sources');
      clear(tb);
      if(!r.sources || !r.sources.length){
        tb.appendChild(el('div','text-muted-foreground','这一场没有任何可读来源'));
        return;
      }
      const hd = el('div','flex items-center gap-2 border-b border-border/40 pb-1 text-muted-foreground');
      [['来源','w-40'],['条数','w-20 text-right'],['弹幕','w-16 text-right'],
       ['进场','w-16 text-right'],['缺','w-14 text-right'],['耗时','w-14 text-right'],['文件','flex-1 min-w-0']]
        .forEach(([t,c])=> hd.appendChild(el('span',c,t)));
      tb.appendChild(hd);
      r.sources.forEach(s=>{
        const row = el('div','flex items-center gap-2 tabular-nums' + (s.isBase ? ' font-semibold' : ''));
        const nm = el('span','w-40 font-medium', s.label);
        if(s.sameAsBase === false) nm.style.color = '#a32d2d';
        row.appendChild(nm);
        row.appendChild(el('span','w-20 text-right', fmtN(s.records)));
        row.appendChild(el('span','w-16 text-right', fmtN(s.danmaku)));
        row.appendChild(el('span','w-16 text-right', fmtN(s.enter)));
        const miss = el('span','w-14 text-right', s.sameAsBase ? '—' : '−' + fmtN(s.missing));
        if(!s.sameAsBase) miss.style.color = '#a32d2d';
        row.appendChild(miss);
        row.appendChild(el('span','w-14 text-right', s.ms ? Math.round(s.ms) + 'ms' : '—'));
        const f = el('span','flex-1 min-w-0 truncate text-muted-foreground',
          s.file + ' · ' + (s.bytes / 1048576).toFixed(2) + 'MB');
        f.title = s.file;
        row.appendChild(f);
        tb.appendChild(row);
      });
      box.appendChild(el('div','mt-2 text-[11px] text-muted-foreground',
        '共 ' + (r.sources.length - 1) + ' 种来源 · 合并基准 ' + fmtN(r.base) + ' 条'
        + (r.hasParquet ? ' · 已启用 parquet 归档' : ' · 这一场还没有 parquet（旧格式）')
        + '。「缺」= 该来源比并集少多少条，标红说明这份格式残缺，不是标准答案'));
    }catch(e){
      clear(tb);
      tb.appendChild(el('div','text-muted-foreground','读取失败：' + (e.message || e)));
    }
  }
  syncSrc();

  // 本场盲盒盈亏（异步；有盲盒才显示）
  const blindBox = el('div','mb-3');
  app.appendChild(blindBox);
  (async ()=>{
    try{
      const b = await api('/api/blind?live=' + encodeURIComponent(id) + '&top=6');
      if(!b || !b.summary || !b.summary.count) return;
      const sm = b.summary;
      blindBox.className = 'mb-3 rounded-xl border border-border/60 bg-card/40 p-4';
      const hd = el('div','mb-2 flex flex-wrap items-baseline gap-2');
      hd.appendChild(el('span','text-sm font-semibold','本场盲盒'));
      hd.appendChild(el('span','text-[11px] text-muted-foreground', sm.count + ' 次'));
      blindBox.appendChild(hd);
      const row = el('div','mb-3 flex flex-wrap items-center gap-4 text-xs tabular-nums');
      row.appendChild(el('span','text-muted-foreground','开出价值 ' + money(sm.gift_value)));
      row.appendChild(el('span','text-muted-foreground','用户实付 ' + money(sm.paid_value)));
      const pf = el('span','font-semibold', (sm.profit > 0 ? '+' : '') + money(sm.profit));
      pf.style.color = sm.profit > 0 ? '#e5484d' : (sm.profit < 0 ? '#30a46c' : '');
      row.appendChild(el('span','text-muted-foreground','盈亏'));
      row.appendChild(pf);
      blindBox.appendChild(row);
      // 用户榜：合并赚/亏去重后按盈亏排序
      const seen = new Map();
      [...(b.users_gain || []), ...(b.users_loss || [])].forEach(u=>{
        if(!seen.has(u.uid)) seen.set(u.uid, u);
      });
      const users = [...seen.values()].sort((x, y)=> y.profit - x.profit).slice(0, 6);
      if(users.length){
        const tbl = el('div','flex flex-col gap-0.5 border-t border-border/40 pt-2');
        users.forEach(u=>{
          const r = el('div','flex items-center gap-2 rounded px-1 py-1 hover:bg-muted/40 text-[11px]');
          const nm = el('span','min-w-0 flex-1 truncate', u.uname || ('uid ' + u.uid));
          if(u.uid){ nm.style.cursor='pointer'; nm.onclick = ()=> location.hash = '#/user/' + u.uid; }
          r.appendChild(nm);
          r.appendChild(el('span','shrink-0 text-muted-foreground', u.count + ' 次'));
          const pv = el('span','shrink-0 font-semibold tabular-nums', (u.profit > 0 ? '+' : '') + money(u.profit));
          pv.style.color = u.profit > 0 ? '#e5484d' : (u.profit < 0 ? '#30a46c' : '');
          r.appendChild(pv);
          tbl.appendChild(r);
        });
        blindBox.appendChild(tbl);
      }
    }catch(e){ /* 无数据或接口失败，静默 */ }
  })();

  const tabs = el('div','mb-3 flex items-center gap-1 border-b border-border/50 pb-2');
  const tabBtns = {};
  [['flow','弹幕流'],['rank','排行']].forEach(([k, label])=>{
    const b = el('button','h-7 rounded-md px-2.5 text-xs font-medium text-muted-foreground hover:bg-muted', label);
    b.onclick = ()=>{ st.tab = k; syncTabs(); };
    tabBtns[k] = b;
    tabs.appendChild(b);
  });
  app.appendChild(tabs);

  const bar = el('div','mb-2 flex flex-wrap items-center justify-between gap-2');
  const left = el('div','flex min-w-0 flex-1 flex-wrap items-center gap-2');
  const sin = el('input','h-8 w-full max-w-xs rounded-lg border border-border/60 bg-background/50 px-2.5 text-xs outline-none placeholder:text-muted-foreground');
  sin.placeholder = '搜索内容 / 用户名 / UID';
  left.appendChild(sin);

  const chips = el('div','flex flex-wrap items-center gap-1');
  [['0','弹幕'],['1','礼物'],['2','舰长'],['3','醒目留言'],['4','进场'],['14','红包']].forEach(([t, label])=>{
    const c = el('button','h-6.5 rounded-full border border-border/60 px-2.5 text-[11px] text-muted-foreground', label);
    c.onclick = ()=>{
      const idx = st.types.indexOf(+t);
      if(idx >= 0){
        st.types.splice(idx,1);
        c.style.background = ''; c.style.color = '';
        c.classList.remove('border-primary/40');
      }else{
        st.types.push(+t);
        c.style.background = 'color-mix(in oklab, var(--primary) 18%, transparent)';
        c.style.color = 'var(--primary)';
      }
      reload();
    };
    chips.appendChild(c);
  });
  left.appendChild(chips);
  bar.appendChild(left);

  const right = el('div','flex items-center gap-2');
  const btnOrder = el('button','h-7 rounded-lg border border-border/60 px-2.5 text-[11px] text-muted-foreground', st.order === 'asc' ? '时间：最早在前' : '时间：最新在前');
  btnOrder.title = '切换事件的时间顺序';
  btnOrder.onclick = ()=>{
    st.order = st.order === 'asc' ? 'desc' : 'asc';
    btnOrder.textContent = st.order === 'asc' ? '时间：最早在前' : '时间：最新在前';
    reload();
  };
  right.appendChild(btnOrder);
  const btnEnter = el('button','h-7 rounded-lg border border-border/60 px-2.5 text-[11px] text-muted-foreground','显示进场');
  btnEnter.onclick = ()=>{ st.hideEnter = !st.hideEnter; btnEnter.textContent = st.hideEnter ? '显示进场' : '隐藏进场'; reload(); };
  right.appendChild(btnEnter);
  bar.appendChild(right);
  app.appendChild(bar);

  const flow = el('div','overflow-hidden rounded-lg border border-border/60 bg-card/20');
  const rankBox = el('div','hidden');
  app.appendChild(flow);
  app.appendChild(rankBox);

  const pager = el('div','uact-pager');
  pager.style.display = 'none';
  app.appendChild(pager);
  const more = pager;

  function syncTabs(){
    Object.entries(tabBtns).forEach(([k,b])=>{
      if(k === st.tab){ b.style.background = 'var(--muted)'; b.style.color = 'var(--foreground)'; }
      else { b.style.background = ''; b.style.color = ''; }
    });
    flow.style.display = st.tab === 'flow' ? '' : 'none';
    rankBox.style.display = st.tab === 'rank' ? '' : 'none';
    bar.style.display = st.tab === 'flow' ? '' : 'none';
    more.style.display = (st.tab === 'flow' && (st.total || 0) > 0) ? '' : 'none';
    if(st.tab === 'rank' && !rankBox.dataset.done) loadRank(rankBox, id);
  }

  function reload(){
    st.kw = sin.value.trim();
    st.uid = /^\d{4,}$/.test(st.kw) ? st.kw : '';
    st.offset = 0;
    st.page = 0;
    clear(flow);
    cntV.textContent = '—';
    loadPage();
  }
  sin.onkeydown = e=>{ if(e.key === 'Enter') reload(); };

  window.__liveCtx = {flow, more, cntV, srcBadge};
  syncTabs();
  await loadPage();
}

function liveQuery(){
  const p = new URLSearchParams();
  p.set('offset', (st.page || 0) * (st.pageSize || 300));
  p.set('limit', st.pageSize || 300);
  if(st.kw && !st.uid) p.set('kw', st.kw);
  if(st.uid) p.set('uid', st.uid);
  if(st.types.length){
    p.set('types', st.types.join(','));
    if(st.types.includes(4)) p.set('enter','1');
  }
  if(!st.hideEnter) p.set('enter','1');
  if(st.src && st.src !== 'auto') p.set('src', st.src);
  if(st.order === 'asc') p.set('order', 'asc');
  return p;
}

function renderLivePager(pager, total){
  if(!pager || !pager.appendChild) return;
  clear(pager);
  const ps = st.pageSize || 300;
  const pages = Math.max(1, Math.ceil(total / ps));
  const cur = (st.page || 0) + 1;
  const btn = (label, disabled, onClick)=>{
    const b = el('button', null, label);
    b.disabled = !!disabled;
    if(!disabled && onClick) b.onclick = onClick;
    return b;
  };
  const go = (p)=>{ st.page = Math.max(0, Math.min(pages - 1, p)); loadPage(); };
  pager.appendChild(btn('« 首页', cur <= 1, ()=> go(0)));
  pager.appendChild(btn('‹ 上一页', cur <= 1, ()=> go(cur - 2)));
  pager.appendChild(el('span', null, `第 ${fmtN(cur)} / ${fmtN(pages)} 页 · 共 ${fmtN(total)} 条`));
  pager.appendChild(btn('下一页 ›', cur >= pages, ()=> go(cur)));
  pager.appendChild(btn('末页 »', cur >= pages, ()=> go(pages - 1)));
}

async function loadPage(){
  if(st.loading) return;
  st.loading = true;
  const ctx = window.__liveCtx || {};
  const flow = ctx.flow, more = ctx.more, cntV = ctx.cntV, srcBadge = ctx.srcBadge;
  try{
    const d = await api('/api/live/' + st.id + '?' + liveQuery());
    // 把「这次到底读了哪个格式」标出来，省得靠感觉判断
    if(srcBadge){
      const used = d.src || '—';
      srcBadge.textContent = used + ' · ' + (d.srcMs > 0 ? Math.round(d.srcMs) + 'ms' : '缓存')
        + (d.srcReq && d.srcReq !== 'auto' && d.srcReq !== used ? '（回退）' : '');
      srcBadge.style.color = used === 'parquet' ? '#0f6e56' : 'var(--muted-foreground)';
      srcBadge.style.background = 'var(--muted)';
      srcBadge.title = '本次解析来源：' + (d.srcLabel || used) + '，原始条数 ' + fmtN(d.srcRaw || 0);
    }
    st.total = d.total;
    if(flow) clear(flow);
    const frag = document.createDocumentFragment();
    d.items.forEach(r=>frag.appendChild(evRow(r)));
    if(flow) flow.appendChild(frag);
    st.offset = (st.page || 0) * (st.pageSize || 300) + d.items.length;
    if(st.total === 0 && flow) flow.appendChild(emptyBox('没有符合筛选的弹幕'));
    if(cntV) cntV.textContent = fmtN(d.total);
    renderLivePager(more, d.total || 0);
    if(more) more.style.display = (st.tab === 'flow' && (d.total || 0) > 0) ? '' : 'none';
  }catch(e){
    if(flow) flow.appendChild(emptyBox('读取失败：' + e.message));
  }
  st.loading = false;
}

function evRow(r){
  const row = el('div','evrow' + (r.type === 4 ? ' enter' : ''));
  row.appendChild(el('span','tm', fmtShort(r.ts, (st.meta && st.meta.start_ts) || 0)));
  const tp = el('span','tp', r.typeName || TYPE_NAME[r.type] || '');
  tp.style.color = TYPE_COLOR[r.type] || 'var(--muted-foreground)';
  row.appendChild(tp);
  const un = el('span','un', (r.uname || (r.uid ? String(r.uid) : '')) + (r.type === 4 ? ' ' : '：'));
  un.title = 'uid ' + r.uid;
  if(r.uid) un.onclick = ()=> location.hash = '#/user/' + r.uid;
  row.appendChild(un);
  const ms = el('span','ms');
  if(r.type === 4) ms.textContent = '进入了直播间';
  else fillMessage(ms, r);
  row.appendChild(ms);
  if(r.type === 14 && r.extra && typeof r.extra === 'object' && r.extra.rp_cond){
    const cd = el('span','shrink-0 rounded px-1.5 py-0.5 text-[10px] bg-rose-500/10 text-rose-600 dark:text-rose-400');
    cd.textContent = '条件：' + r.extra.rp_cond;
    cd.title = '红包信息：' + JSON.stringify(r.extra);
    row.appendChild(cd);
  }
  if(r.type !== 4) row.appendChild(priceCell(r));
  // 单条删除：写墓碑（/api/live/<id>/danmaku-delete），只让这一行从列表里消失，
  // 不改源文件。删错了把 data/_deleted_danmaku.json 里对应项去掉就能恢复。
  if(r.delKey){
    const db = el('button','shrink-0 ml-auto rounded border border-border/50 px-1.5 py-0 text-[10px] text-muted-foreground hover:text-destructive hover:border-destructive/40','删除');
    db.title = '从列表里删掉这一条（写墓碑，不改源文件；删错可去 data/_deleted_danmaku.json 恢复）';
    db.onclick = async (ev)=>{
      ev.stopPropagation();
      if(!window.confirm('删掉这一条？\n\n' + (r.uname || '') + '：' + (r.message || r.typeName || '') ) ) return;
      db.disabled = true; db.textContent = '…';
      try{
        const res = await api(`/api/live/${st.id}/danmaku-delete`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({keys:[r.delKey]})});
        if(res && res.ok){ row.remove(); }
        else { alert('删除失败：' + ((res && res.error) || '未知错误')); db.disabled = false; db.textContent = '删除'; }
      }catch(e){ alert('删除失败：' + (e.message || e)); db.disabled = false; db.textContent = '删除'; }
    };
    row.appendChild(db);
  }
  return row;
}

async function loadRank(box, liveId){
  box.dataset.done = '1';
  box.appendChild(el('div','py-10 text-center text-xs text-muted-foreground','榜单计算中…'));
  try{
    const d = await api(`/api/live/${liveId}/top`);
    clear(box);
    box.className = 'grid gap-3 sm:grid-cols-2';
    const mk = (title, items, unit)=>{
      const card = el('div','overflow-hidden rounded-lg border border-border/60 bg-card/20');
      const hd = el('div','flex items-center justify-between border-b border-border/40 px-3 py-2');
      hd.appendChild(el('span','text-xs font-semibold text-foreground', title));
      hd.appendChild(el('span','text-[11px] text-muted-foreground','前 100 名榜单'));
      card.appendChild(hd);
      const list = el('div','flex flex-col divide-y divide-border/40');
      if(!items.length) list.appendChild(el('div','py-10 text-center text-xs text-muted-foreground','暂无排行数据'));
      items.slice(0,50).forEach((it,i)=>{
        const r = el('div','flex items-center justify-between gap-2 rounded px-1 py-2 transition-colors hover:bg-muted/30');
        const l = el('div','flex min-w-0 flex-1 items-center gap-3');
        l.appendChild(el('span','size-6 shrink-0 text-center text-xs text-muted-foreground tabular-nums', String(i+1)));
        const u = el('span','min-w-0 truncate text-[13px] font-medium text-info hover:underline', it.uname || String(it.uid));
        u.style.cursor = 'pointer';
        u.onclick = ()=> location.hash = '#/user/' + it.uid;
        l.appendChild(u);
        r.appendChild(l);
        r.appendChild(el('span','shrink-0 text-xs font-medium tabular-nums', unit === '¥' ? '¥' + Number(it.value).toFixed(2) : fmtN(it.value)));
        list.appendChild(r);
      });
      card.appendChild(list);
      box.appendChild(card);
    };
    mk('弹幕榜', d.danmaku);
    mk('付费榜', d.paid, '¥');
  }catch(e){
    clear(box);
    box.appendChild(emptyBox('榜单读取失败：' + e.message));
  }
}

/* ---------- 搜索页 ---------- */
let CUR_Q = '';
async function pageSearch(q, types, opts){
  CUR_Q = q || '';
  const OPTS = opts || {};
  const tsel = String(types || '0').split(',').filter(Boolean);
  clear(app);

  const head = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 px-3 py-2.5');
  const form = el('div','relative flex items-center');
  const inp = el('input','h-8.5 w-full rounded-md border border-border/70 bg-background/70 pl-3 pr-8 text-[13px] font-medium tracking-tight outline-none placeholder:text-muted-foreground');
  inp.placeholder = '弹幕内容（可留空；空格分词，-开头排除），例如：奶绿 珍珠 -无糖';
  inp.value = q || '';
  const go = el('button','absolute right-2 flex size-5 items-center justify-center rounded text-muted-foreground hover:text-foreground');
  go.innerHTML = '<svg viewBox="0 0 24 24" class="size-3.5" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';
  form.append(inp, go);
  // 统一构造搜索参数：q / types / 高级过滤（指定主播、发言人、精确匹配）一起带上。
  // 之前这里只拼了 q，导致「指定主播」等条件提交后、请求时全被丢掉 —— 搜出来还是全站。
  const mkParams = (qv, tv)=>{
    const p = new URLSearchParams({q: qv || '', types: ((tv ?? tsel.join(',')) || '0')});
    if(OPTS.channel) p.set('channel', OPTS.channel);
    if(OPTS.uname) p.set('uname', OPTS.uname);
    if(OPTS.uid) p.set('uid', OPTS.uid);
    if(OPTS.exact) p.set('exact', '1');
    return p;
  };
  const submit = ()=>{ location.hash = '#/search?' + mkParams(inp.value.trim()).toString(); };
  go.onclick = submit;
  inp.onkeydown = e=>{ if(e.key === 'Enter') submit(); };
  head.appendChild(form);

  const tips = el('div','mt-2.5 flex flex-wrap items-center gap-2 rounded-lg border border-border/50 bg-muted/30 px-3 py-2 text-xs text-muted-foreground');
  tips.appendChild(el('span','shrink-0 font-medium','快捷填入：'));
  [['奶绿','单词'],['奶绿 珍珠','多词'],['-无糖','排除']].forEach(([ex, tip])=>{
    const b = el('button','inline-flex items-center gap-1 rounded-full border border-border/40 bg-muted/50 px-2.5 py-0.5 text-[11px] hover:bg-muted');
    b.textContent = ex;
    b.title = tip;
    b.onclick = ()=>{ inp.value = ex; submit(); };
    tips.appendChild(b);
  });
  head.appendChild(tips);

  // 类型切换：默认只看弹幕，避免搜「灯牌」被 37 万条礼物「粉丝团灯牌」淹没
  const TABS = [['0','弹幕'],['1','礼物'],['2','舰长'],['3','醒目留言'],['14','红包'],['all','全部']];
  const tabBar = el('div','mt-2.5 flex flex-wrap items-center gap-1');
  tabBar.appendChild(el('span','mr-1 text-[11px] text-muted-foreground','范围：'));
  TABS.forEach(([val, label])=>{
    const on = tsel.includes(val) || (val === '0' && !tsel.length);
    const b = el('button','h-6.5 rounded-full border border-border/60 px-2.5 text-[11px]', label);
    if(on){
      b.style.background = 'color-mix(in oklab, var(--primary) 18%, transparent)';
      b.style.color = 'var(--primary)';
      b.style.borderColor = 'transparent';
    } else {
      b.style.color = 'var(--muted-foreground)';
    }
    b.onclick = ()=>{
      const v = val === 'all' ? 'all' : val;
      // 切类型不要把手上的过滤条件（指定主播等）丢掉
      location.hash = '#/search?' + mkParams(q || '', v).toString();
    };
    tabBar.appendChild(b);
  });
  head.appendChild(tabBar);

  // 高级过滤条件标签（从查询页带过来的）
  const filters = [];
  if(OPTS.channel) filters.push(['直播间 uid ' + OPTS.channel, 'channel']);
  if(OPTS.uname) filters.push(['发言人 ' + OPTS.uname, 'uname']);
  if(OPTS.uid) filters.push(['发言人 uid ' + OPTS.uid, 'uid']);
  if(OPTS.exact) filters.push(['精确匹配', 'exact']);
  if(filters.length){
    const frow = el('div','mt-1.5 flex flex-wrap items-center gap-1.5');
    filters.forEach(([label, key])=>{
      const tag = el('span','inline-flex items-center gap-1 rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-primary', label);
      const x = el('span','cursor-pointer opacity-60 hover:opacity-100','✕');
      x.onclick = ()=>{
        const p3 = new URLSearchParams({q: q || '', types: tsel.join(',')});
        if(key !== 'channel' && OPTS.channel) p3.set('channel', OPTS.channel);
        if(key !== 'uname' && OPTS.uname) p3.set('uname', OPTS.uname);
        if(key !== 'uid' && OPTS.uid) p3.set('uid', OPTS.uid);
        if(key !== 'exact' && OPTS.exact) p3.set('exact', '1');
        location.hash = '#/search?' + p3.toString();
      };
      tag.appendChild(x);
      frow.appendChild(tag);
    });
    frow.appendChild(el('span','text-[10px] text-muted-foreground','（点 ✕ 移除该条件）'));
    head.appendChild(frow);
  }

  app.appendChild(head);

  if(!q && !OPTS.channel && !OPTS.uname) return;
  const body = el('div','flex flex-col gap-3');
  app.appendChild(body);
  body.appendChild(el('div','py-10 text-center text-xs text-muted-foreground',
    '搜索中…先出 50 条，全站要扫 5,000 多万条弹幕，通常数秒；指定主播后会快很多（毫秒级）。'));

  // 首屏不要总数：全站扫一遍 5~10 秒，先让结果出来，条数单独再问
  const firstP = mkParams(q); firstP.set('count', '0');
  const d = await api('/api/search?' + firstP.toString());
  clear(body);

  // 后端的明确提示：单字太慢、索引查询出错——别让人对着 0 条结果猜
  if(d.note || d.indexError){
    body.appendChild(el('div','rounded-lg border border-border/60 bg-muted/40 px-3 py-2 text-xs leading-relaxed text-muted-foreground',
      d.note || ('索引查询出错：' + d.indexError)));
  }

  const meta = el('div','flex flex-wrap items-center gap-3 text-xs text-muted-foreground');
  meta.appendChild(el('span', null, `主播 ${d.channels.length}`));
  meta.appendChild(el('span', null, `场次 ${d.sessions.length}`));
  let applyCount = null;                // 弹幕块注册的回调：条数后到时更新按钮
  let scopeEl = null;                   // 「弹幕 · N 条命中」那行小标题
  const hitsSpan = el('span', null, d.hitsCapped ? '' : '');
  if(d.index) meta.appendChild(hitsSpan);
  const setHits = (hits, capped)=>{
    hitsSpan.textContent = `弹幕命中 ${fmtN(hits)}${capped ? '+' : ''}` +
      (capped ? '（到 1000 就没再数了）' : '');
  };
  if(d.index) setHits(d.hits || 0, d.hitsCapped);
  body.appendChild(meta);

  if(d.channels.length){
    body.appendChild(el('div','mt-1 text-xs font-semibold uppercase tracking-wider text-muted-foreground','主播'));
    const box = el('div','grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3');
    d.channels.forEach(c=>{
      const card = a('#/channel/' + c.uid, 'group flex items-center gap-3 rounded-xl border border-border/60 bg-card/40 p-3 hover:bg-muted/40');
      const av = el('div','flex size-9 shrink-0 items-center justify-center rounded-lg border border-border/60 bg-muted text-sm font-semibold text-primary');
      av.textContent = (c.name || '?').slice(0,1);
      card.appendChild(av);
      const t = el('div','min-w-0');
      t.appendChild(el('div','truncate text-sm font-semibold group-hover:text-primary', c.name || '(无名)'));
      t.appendChild(el('div','text-[11px] text-muted-foreground', `${fmtN(c.n)} 场 · ${wan(c.dm)} 弹幕`));
      card.appendChild(t);
      box.appendChild(card);
    });
    body.appendChild(box);
  }

  if(d.sessions.length){
    body.appendChild(el('div','mt-1 text-xs font-semibold uppercase tracking-wider text-muted-foreground','场次'));
    const list = el('div','flex flex-col gap-2');
    d.sessions.forEach(s=>{
      const card = a('#/live/' + s.live_id, 'flex items-center justify-between gap-2 rounded-lg border border-border/60 bg-card/30 px-3 py-2 hover:bg-muted/40');
      const l = el('div','min-w-0');
      const t = el('div','truncate text-[13px] font-medium');
      t.appendChild(highlight(s.title || '(无标题)', q));
      l.appendChild(t);
      l.appendChild(el('div','text-[11px] text-muted-foreground', `${s.channel_name || ''} · ${fmtDT(s.start_ts)} · ${fmtN(s.danmakus)} 弹幕`));
      card.appendChild(l);
      list.appendChild(card);
    });
    body.appendChild(list);
  }

  // 单条结果渲染（新样式：时间 + 发言人：内容）
  const dmRow = r=>{
    const row = el('div','uact-row' + (r.type === 4 ? ' enter' : ''));
    const tp = el('span','tp', TYPE_NAME[r.type] || String(r.type));
    tp.style.color = TYPE_COLOR[r.type] || 'var(--muted-foreground)';
    row.appendChild(tp);
    row.appendChild(el('span','t', r.ts ? fmtDT(r.ts) : ''));
    const unameTxt = r.uname || (r.uid ? String(r.uid) : '') || '匿名';
    const sep = r.type === 4 ? ' ' : '：';
    let who;
    if(r.uid){
      who = a('#/user/' + r.uid, 'who', unameTxt + sep);
      who.title = '查看用户 ' + unameTxt + ' 的全部互动（uid ' + r.uid + '）';
    }else{
      who = el('span','who', unameTxt + sep);
    }
    row.appendChild(who);
    if(r.type === 4){
      row.appendChild(el('span','msg','进入了直播间'));
    }else{
      const msg = el('span','msg');
      fillMessageHL(msg, r, q);
      row.appendChild(msg);
      const pc = priceCell(r, 'price');
      if(pc.textContent) row.appendChild(pc);
    }
    return row;
  };

  if((d.danmaku || []).length){
    const scopeName = tsel.includes('all') ? '全部互动'
      : tsel.length === 1 ? (TYPE_NAME[Number(tsel[0])] || '弹幕') : '所选类型';
    scopeEl = el('div','mt-1 text-xs font-semibold uppercase tracking-wider text-muted-foreground',
      scopeName + ' · ' + (d.hits ? fmtN(d.hits) + (d.hitsCapped ? '+' : '') : '…') + ' 条命中');
    body.appendChild(scopeEl);

    // 时间排序：只影响“同一场次内”的先后 —— 不重新查询、不动分页（用户反馈：
    // 原先前端把 order 发给后端重新排序，切换一下要重新全扫 10s+，还不如自己翻页）。
    // 场次之间的先后由后端排序（按时间最新在前）决定；这里只在本地翻转每个组内的行。
    let innerOrder = 'desc';
    const sbar = el('div','uact-tools');
    const bSort = el('button', null, innerOrder === 'asc' ? '场次内时间：最早在前' : '场次内时间：最新在前');
    bSort.title = '只调整同一场次内弹幕的先后顺序；不重新搜索、不影响场次次序';
    sbar.appendChild(bSort);
    const mWrap = el('label','uact-seg');
    const mChk = el('input',''); mChk.type = 'checkbox'; mChk.checked = true;
    mWrap.append(mChk, el('span', null, '同场次弹幕合并'));
    mWrap.title = '按场次把同一直播间的弹幕/进场/礼物放在同一张卡片里';
    sbar.appendChild(mWrap);
    body.appendChild(sbar);

    const list = el('div','flex flex-col gap-2');
    body.appendChild(list);
    const seen = new Set();
    const fp = r => r.ts + '_' + r.uid + '_' + (r.live_key || '') + '_' + (r.message || '').slice(0, 30);

    const drawGrouped = (rows)=>{
      clear(list);
      const items = rows.slice();
      if(!mChk.checked){
        // 不合并时：整体按时间排序（组内顺序就用 innerOrder）
        items.sort((a,b)=> innerOrder === 'asc' ? a.ts - b.ts : b.ts - a.ts);
        items.forEach(r=> list.appendChild(dmRow(r)));
        return;
      }
      // 按场次分组：live_key 相同 = 同一直播间同一场
      const groups = new Map();
      items.forEach(r=>{
        const k = String(r.live_key || r.live_id || '') || ('solo_' + r.ts + '_' + r.uid);
        if(!groups.has(k)) groups.set(k, []);
        groups.get(k).push(r);
      });
      // 场次之间保持后端返回的先后（最新场次在前）；场次内按 innerOrder 排
      const frag = document.createDocumentFragment();
      groups.forEach((grp)=>{
        grp.sort((a,b)=> innerOrder === 'asc' ? a.ts - b.ts : b.ts - a.ts);
        const first = grp[0];
        const card = el('div','uact-group');
        const hd = el('div','uact-head');
        const who = first.channel_name || first.channel_uid || '';
        const title = first.title || '';
        if(who){
          const nm = a('#/channel/' + first.channel_uid, 'who', who);
          hd.appendChild(nm);
        }
        if(title){
          const t = a(liveHref(first), 'ttl', title);
          t.title = title;
          hd.appendChild(t);
        }
        hd.appendChild(el('span','cnt', grp.length + ' 条'));
        card.appendChild(hd);
        grp.forEach(r=> card.appendChild(dmRow(r)));
        frag.appendChild(card);
      });
      list.appendChild(frag);
    };

    // 翻页：每页 PAGE_SIZE 条；数据来自 /api/search_danmaku 的整批缓存（首次翻页会扫一次，之后秒出）
    const PAGE_SIZE = 100;
    let all = [];
    d.danmaku.forEach(r=>{
      const k = fp(r);
      if(seen.has(k)) return;
      seen.add(k);
      all.push(r);
    });
    drawGrouped(all);
    mChk.onchange = ()=> drawGrouped(all);
    bSort.onclick = ()=>{
      innerOrder = innerOrder === 'asc' ? 'desc' : 'asc';
      bSort.textContent = innerOrder === 'asc' ? '场次内时间：最早在前' : '场次内时间：最新在前';
      drawGrouped(all);
    };

    let curPage = 0;                    // 0 = 首屏页
    let totalHits = d.hits || 0;        // 0 = 还没数
    let cappedFlag = !!d.hitsCapped;
    const pager = el('div','uact-pager');
    body.appendChild(pager);

    const goPage = async (pg)=>{
      pg = Math.max(0, pg);
      try{
        const pq = mkParams(q);
        pq.set('offset', pg * PAGE_SIZE);
        pq.set('limit', PAGE_SIZE);
        const nd = await api('/api/search_danmaku?' + pq.toString());
        const rows = (nd.items || []).slice();
        const uniq = [];
        const s2 = new Set();
        rows.forEach(r=>{ const k = fp(r); if(s2.has(k)) return; s2.add(k); uniq.push(r); });
        all = uniq;
        seen.clear(); uniq.forEach(r=> seen.add(fp(r)));
        curPage = pg;
        drawGrouped(all);
        renderSearchPager();
      }catch(e){
        list.appendChild(emptyBox('读取失败：' + e.message));
      }
    };

    const renderSearchPager = ()=>{
      clear(pager);
      const total = totalHits || all.length;
      const pagesN = Math.max(1, Math.ceil(total / PAGE_SIZE));
      const cur = curPage + 1;
      const btn = (label, disabled, onClick)=>{
        const b = el('button', null, label);
        b.disabled = !!disabled;
        if(!disabled && onClick) b.onclick = onClick;
        return b;
      };
      pager.appendChild(btn('« 首页', cur <= 1, ()=> goPage(0)));
      pager.appendChild(btn('‹ 上一页', cur <= 1, ()=> goPage(cur - 2)));
      pager.appendChild(el('span', null, `第 ${fmtN(cur)} / ${fmtN(pagesN)} 页 · 共 ${fmtN(total)}${cappedFlag ? '+' : ''} 条`));
      pager.appendChild(btn('下一页 ›', cur >= pagesN, ()=> goPage(cur)));
      pager.appendChild(btn('末页 »', cur >= pagesN, ()=> goPage(pagesN - 1)));
    };
    renderSearchPager();
    applyCount = (hits, capped)=>{
      totalHits = hits || 0;
      cappedFlag = !!capped;
      renderSearchPager();
    };
  }

  if(!d.channels.length && !d.sessions.length && !(d.danmaku || []).length){
    body.appendChild(emptyBox(d.index ? '没有找到匹配内容' : '弹幕内容搜索需要先建索引：双击「重建索引.bat」'));
  }

  // 条数单独问一次：全站要再扫一遍（5~10 秒），不挡着先看内容
  if(d.index && !d.hits){
    (async ()=>{
      try{
        const cp = mkParams(q); cp.delete('limit'); cp.delete('offset');
        const c = await api('/api/search_count?' + cp.toString());
        setHits(c.hits || 0, c.capped);
        if(typeof applyCount === 'function') applyCount(c.hits || 0, c.capped);
        if(scopeEl) scopeEl.textContent = scopeEl.textContent.replace(/·\s*…\s*条命中/,
          '· ' + fmtN(c.hits || 0) + (c.capped ? '+' : '') + ' 条命中');
      }catch(e){ /* 数不出来就算了，不影响看结果 */ }
    })();
  }
}

/* ---------- 查询入口页 ---------- */
async function pageQuery(){
  document.title = '查询 · BiliLiveDanmakuRec';
  clear(app);
  app.appendChild(el('h1','mb-4 text-base font-semibold','查询'));

  // 统一查询：弹幕内容 / 主播 / 发言人 三个条件只要有一个非空就能查
  // （原「用户信息查询」与「弹幕内容查询」合并到这一个卡片；uid 查记录/查直播保留为入口按钮）
  const c1 = el('div','rounded-xl border border-border/60 bg-card/40 p-4');
  c1.appendChild(el('div','mb-3 text-sm font-semibold','查询'));
  c1.appendChild(el('div','mb-2 text-[11px] text-muted-foreground',
    '弹幕内容、主播、发言人任意填一项即可查询；都不填时不查。'));
  const mkInp = ph => el('input','h-9 w-full rounded-lg border border-border/70 bg-background/70 px-3 text-sm outline-none placeholder:text-muted-foreground', '');
  const qInp = mkInp(); qInp.placeholder = '弹幕内容（空格分隔多个词，-开头为排除词，可留空）';
  const exInp = mkInp(); exInp.placeholder = '附加排除词（空格分隔，可选）';
  const unInp = mkInp(); unInp.placeholder = '发言人（名字或 UID，留空为全站）';
  const exRow = el('label','mt-2 flex items-center gap-2 text-xs text-muted-foreground');
  const exChk = el('input', ''); exChk.type = 'checkbox';
  exRow.append(exChk, el('span', null, '精确匹配（整条完全一致；默认为模糊包含）'));

  // 指定主播：和主页「搜索主播」一样按 主播名/曾用名/UID 搜出候选下拉，选中后填入 uid；
  // 也允许直接手输纯数字 uid / 直播间号（保留原来的用法）。
  const chWrap = el('div','relative mt-2');
  const chInp = mkInp();
  chInp.placeholder = '主播（搜主播名 / 曾用名 / UID，留空为全站）';
  chInp.autocomplete = 'off';
  chWrap.appendChild(chInp);
  const chSug = el('div','absolute left-0 top-full z-30 mt-1 hidden max-h-64 w-full overflow-auto ' +
                     'rounded-lg border border-border/60 bg-card p-1 shadow-lg');
  chSug.style.maxHeight = 'min(46vh, 320px)';
  chSug.style.overflowY = 'auto';
  chSug.style.overscrollBehavior = 'contain';
  chWrap.appendChild(chSug);

  let chSeq = 0, chTimer = null, chPick = null, chFirstPick = null;   // chPick: 已选中的主播 uid；chFirstPick: 下拉第一个候选的选中回调
  const hideChSug = ()=>{ chSug.classList.add('hidden'); chSug.innerHTML = ''; };
  const drawChSug = (items, kw)=>{
    clear(chSug);
    if(!items.length){
      chSug.appendChild(el('div','px-2 py-2 text-center text-[11px] text-muted-foreground',
        kw ? '没有匹配的主播' : '输入关键字搜索主播'));
      chSug.classList.remove('hidden');
      return;
    }
    items.forEach((c, idx)=>{
      const row = el('div','flex items-center gap-2 rounded px-2 py-1.5 hover:bg-muted cursor-pointer');
      row.appendChild(el('span','min-w-0 flex-1 truncate text-xs', c.name || '(无名)'));
      row.appendChild(el('span','shrink-0 text-[10px] tabular-nums text-muted-foreground',
        'UID ' + c.uid + (c.room_id ? ' · 房间 ' + c.room_id : '')));
      // mousedown 阻止默认：别让 blur 先触发把下拉藏掉，click 还没跑
      row.onmousedown = ev => ev.preventDefault();
      const pick = ()=>{
        chPick = String(c.uid);
        chInp.value = c.name ? (c.name + '（' + c.uid + '）') : String(c.uid);
        hideChSug();
      };
      if(idx === 0) chFirstPick = pick;
      row.onclick = pick;
      chSug.appendChild(row);
    });
    chSug.classList.remove('hidden');
  };
  const runChSug = ()=>{
    const kw = chInp.value.trim();
    if(!kw){ hideChSug(); return; }
    if(/^\d+$/.test(kw)){ hideChSug(); return; }    // 纯数字当 uid/房间号，不用搜
    const my = ++chSeq;
    api('/api/channels?size=10&q=' + encodeURIComponent(kw)).then(r=>{
      if(my !== chSeq) return;
      drawChSug((r && r.items) || [], kw);
    }).catch(()=>{ if(my === chSeq){ clear(chSug); chSug.appendChild(el('div','px-2 py-2 text-[11px] text-destructive','搜索失败')); chSug.classList.remove('hidden'); } });
  };
  chInp.oninput = ()=>{
    chPick = null;                      // 改了文字就说明没选中之前的候选
    if(chTimer) clearTimeout(chTimer);
    chTimer = setTimeout(runChSug, 250);
  };
  chInp.onfocus = ()=>{ if(chInp.value.trim() && !chPick) runChSug(); };
  chInp.onblur = ()=> setTimeout(hideChSug, 150);
  chInp.onkeydown = e=>{
    if(e.key === 'Escape') hideChSug();
    if(e.key === 'Enter' && !chPick && chInp.value.trim() && chFirstPick && !chSug.classList.contains('hidden')){
      // 回车时下拉是第一个候选：直接选中，避免把名字当 uid 提交出空结果
      chFirstPick(); e.preventDefault();
    }
  };

  [qInp, chWrap, unInp, exInp].forEach(i=>c1.appendChild(i));
  c1.appendChild(exRow);
  const go = el('button','mt-3 w-full rounded-lg bg-primary px-3 py-2 text-xs font-semibold text-primary-foreground hover:opacity-90','查询');
  go.onclick = ()=>{
    const q = qInp.value.trim();
    const un = unInp.value.trim();
    const chRaw = chInp.value.trim();
    // 指定主播：从候选中选过 → 用选中的 uid；否则输入框里手输的（纯数字 uid / 房间号）
    const chVal = chPick || (/^\d+$/.test(chRaw) ? chRaw : '');
    // 发言人框填纯数字 → 当发言人 uid 精确查（e.uid=?），不再拿数字去模糊匹配名字
    const unIsUid = /^\d+$/.test(un);
    if(!q && !chVal && !un){ qInp.focus(); return; }
    const ex = exInp.value.trim().split(/[\s,，]+/).filter(Boolean).map(w => '-' + w).join(' ');
    const p2 = new URLSearchParams();
    p2.set('q', (q + (ex && q ? ' ' + ex : (ex ? ex : ''))).trim());
    if(chVal) p2.set('channel', chVal);
    if(un){ if(unIsUid) p2.set('uid', un); else p2.set('uname', un); }
    if(exChk.checked) p2.set('exact', '1');
    location.hash = '#/search?' + p2.toString();
  };
  qInp.onkeydown = e=>{ if(e.key === 'Enter') go.click(); };
  chInp.onkeydown = e=>{ if(e.key === 'Enter' && !(!chPick && chInp.value.trim() && chFirstPick && !chSug.classList.contains('hidden'))) go.click(); };
  c1.appendChild(go);

  // uid 快捷入口（原「用户信息查询」）：查记录 / 查直播
  const uidRow = el('div','mt-3 flex flex-wrap items-center gap-2 border-t border-border/50 pt-3');
  uidRow.appendChild(el('span','text-[11px] text-muted-foreground','按 UID：'));
  const uidInp = el('input','h-8 w-40 rounded-lg border border-border/70 bg-background/70 px-3 text-xs outline-none placeholder:text-muted-foreground');
  uidInp.placeholder = '输入 uid';
  const cls = 'rounded-lg border border-border/60 bg-card/60 px-3 py-1.5 text-xs font-medium hover:bg-muted';
  const btnRec = el('button', cls, '查记录');
  const btnLive = el('button', cls, '查直播');
  btnRec.onclick = ()=>{
    const v = uidInp.value.trim();
    if(!v){ uidInp.focus(); return; }
    location.hash = '#/user/' + v;
  };
  btnLive.onclick = ()=>{
    const v = uidInp.value.trim();
    if(!v){ uidInp.focus(); return; }
    location.hash = '#/channel/' + v;
  };
  uidInp.onkeydown = e=>{ if(e.key === 'Enter') btnRec.click(); };
  uidRow.append(uidInp, btnRec, btnLive);
  c1.appendChild(uidRow);
  c1.appendChild(el('div','mt-1.5 text-[11px] leading-relaxed text-muted-foreground',
    '查记录：这个 uid 在所有直播间的发言/互动；查直播：如果它是主播，进入其主页看全部场次。'));

  app.appendChild(c1);
}

/* ---------- 改场次信息（真落盘：json + parquet + state.db + 重建索引） ----------
   页面的标题来自 state.db，索引里的场次表来自 场次信息.json，parquet 里还冗余存一份。
   所以保存时后端三处一起写并重建索引 —— 不是只盖一层显示。 */
function msToInput(ms){
  if(!ms) return '';
  const d = new Date(Number(ms));
  if(isNaN(d.getTime())) return '';
  const p = n=>String(n).padStart(2,'0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function inputToMs(v){
  if(!v) return 0;
  const t = new Date(v).getTime();
  return isNaN(t) ? 0 : t;
}

/* ---------- 场次合并（主播页选中 ≥2 场后弹） ---------- */
function openMergeDialog(ids, onDone){
  const mask = el('div','fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4');
  const box = el('div','w-full max-w-[620px] rounded-xl border border-border/60 bg-card p-5 shadow-xl');
  box.appendChild(el('div','mb-1 text-sm font-semibold','合并场次'));
  box.appendChild(el('div','mb-3 text-[11px] leading-relaxed text-muted-foreground',
    '合并到最早开播的那场：保留它的 live_id 和目录名，事件按类型去重（弹幕精确、'
    + '礼物/舰长/SC ±5 秒一对一）。其余目录整场移到 _backups，随时能搬回来。'));
  const info = el('div','mb-3 rounded-lg border border-border/50 bg-muted/30 p-3 text-[11px] leading-relaxed','正在统计…');
  box.appendChild(info);
  const status = el('div','mb-3 min-h-[16px] text-[11px] text-muted-foreground','');
  box.appendChild(status);
  const bar = el('div','flex justify-end gap-2');
  const cancel = el('button','rounded-lg border border-border/60 px-3 py-1.5 text-xs hover:bg-muted','取消');
  const go = el('button','rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-40','确认合并');
  go.disabled = true;
  bar.append(cancel, go);
  box.appendChild(bar);
  mask.appendChild(box);
  document.body.appendChild(mask);
  const close = ()=> mask.remove();
  cancel.onclick = close;
  dismissOnMaskClick(mask, close);

  let prev = null;
  api('/api/sessions/merge', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({live_ids: ids, dry_run: true})}).then(r=>{
    prev = r;
    clear(info);
    const line1 = el('div','mb-1 text-sm font-semibold text-foreground',
      fmtN(r.records_before) + ' 条 → ' + fmtN(r.records_after) + ' 条');
    line1.appendChild(el('span','ml-2 text-[11px] font-normal text-muted-foreground',
      '去重 ' + fmtN(r.deduped) + ' 条'));
    info.appendChild(line1);
    info.appendChild(el('div','text-muted-foreground',
      fmtDT(r.start_ts) + ' → ' + fmtDT(r.stop_ts) + '（' + durStr(r.start_ts, r.stop_ts) + '）'));
    info.appendChild(el('div','mt-1 text-muted-foreground',
      '弹幕 ' + fmtN(r.danmakus) + ' · 收益 ' + (r.income ? money(r.income) : '—')));
    info.appendChild(el('div','mt-2 font-medium text-foreground','基准场：' + (r.target.folder || '')));
    const ul = el('div','mt-1 space-y-0.5');
    (r.archive || []).forEach(f=>{
      const row = el('div','text-muted-foreground','· ' + f);
      ul.appendChild(row);
    });
    if(r.archive && r.archive.length) info.appendChild(ul);
    go.disabled = false;
  }).catch(e=>{
    info.textContent = '✗ ' + (e.message || '统计失败');
    info.className = 'mb-3 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-[11px] text-destructive';
  });

  go.onclick = async ()=>{
    if(!prev) return;
    go.disabled = true; go.style.opacity = '0.6';
    status.textContent = '合并中…（写盘 + 重建索引）';
    try{
      const r = await api('/api/sessions/merge', {method:'POST',
        headers:{'Content-Type':'application/json'},
        body: JSON.stringify({live_ids: ids, target: prev.target.live_id})});
      status.textContent = '✓ 已合并：' + fmtN(r.records_after) + ' 条'
        + (r.folder_moved ? ' · 目录已改名' : '')
        + (r.index_note ? ' · ' + r.index_note : '')
        + ' · 已开始重建索引';
      status.className = 'mb-3 min-h-[16px] text-[11px] text-emerald-600 dark:text-emerald-400';
      setTimeout(()=>{ close(); if(onDone) onDone(); }, 1100);
    }catch(e){
      status.textContent = '✗ ' + (e.message || '合并失败');
      status.className = 'mb-3 min-h-[16px] text-[11px] text-destructive';
      go.disabled = false; go.style.opacity = '';
    }
  };
}

/* ---------- 场次切分（场次页「分割」） ---------- */
function openLiveSplit(s, onDone){
  const mask = el('div','fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4');
  const box = el('div','w-full max-w-[600px] rounded-xl border border-border/60 bg-card p-5 shadow-xl');
  box.appendChild(el('div','mb-1 text-sm font-semibold','把这一场切成两场'));
  box.appendChild(el('div','mb-3 text-[11px] leading-relaxed text-muted-foreground',
    '跨天没关的会话会变成「一场几十小时」。选一个时间点切开：前半留在原场次，'
    + '后半新建目录和新 live_id，两边都重建索引，数据一条不丢。'));

  const candBox = el('div','mb-3 max-h-56 space-y-1 overflow-auto rounded-lg border border-border/50 p-2','正在分析互动间隔…');
  box.appendChild(candBox);

  const cls = 'h-8 w-full rounded-lg border border-border/60 bg-background px-2 text-xs';
  const mrow = el('div','mb-2 grid gap-2 sm:grid-cols-2');
  const tWrap = el('div');
  tWrap.appendChild(el('div','mb-1 text-[11px] text-muted-foreground','或者直接指定切点'));
  const tInp = el('input', cls); tInp.type = 'datetime-local';
  tWrap.appendChild(tInp);
  const nWrap = el('div');
  nWrap.appendChild(el('div','mb-1 text-[11px] text-muted-foreground','后半场标题（可改）'));
  const nInp = el('input', cls); nInp.value = s.title || '';
  nWrap.appendChild(nInp);
  mrow.append(tWrap, nWrap);
  box.appendChild(mrow);

  const preview = el('div','mb-3 min-h-[16px] text-[11px] text-muted-foreground','');
  box.appendChild(preview);

  const bar = el('div','flex justify-end gap-2');
  const cancel = el('button','rounded-lg border border-border/60 px-3 py-1.5 text-xs hover:bg-muted','取消');
  const go = el('button','rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground','预览');
  bar.append(cancel, go);
  box.appendChild(bar);
  mask.appendChild(box);
  document.body.appendChild(mask);
  const close = ()=> mask.remove();
  cancel.onclick = close;
  dismissOnMaskClick(mask, close);

  let at = 0, previewed = null;      // previewed = 上次预览用的参数，变了就重新预览

  const params = ()=>({
    at_ts: at || inputToMs(tInp.value) || 0,
    title: nInp.value.trim() || (s.title || ''),
  });
  const invalidate = ()=>{ previewed = null; go.textContent = '预览'; };

  api('/api/live/' + encodeURIComponent(s.live_id) + '/split-points').then(r=>{
    clear(candBox);
    if(!r.points || !r.points.length){
      candBox.appendChild(el('div','text-[11px] text-muted-foreground',
        '这一场没有 ≥20 分钟的互动中断（' + fmtN(r.total || 0) + ' 条事件），只能手动指定切点。'));
    }else{
      candBox.appendChild(el('div','mb-1 text-[11px] font-medium text-muted-foreground',
        '互动中断最大的几处（点一个选它）：'));
      r.points.forEach((p, i)=>{
        const row = el('label','flex cursor-pointer items-start gap-2 rounded px-1 py-0.5 text-[11px] hover:bg-muted/60');
        const radio = el('input'); radio.type = 'radio'; radio.name = 'splitpt'; radio.value = String(p.at_ts);
        if(i === 0){ radio.checked = true; at = p.at_ts; }
        radio.onchange = ()=>{ at = p.at_ts; tInp.value = ''; invalidate(); };
        row.appendChild(radio);
        const txt = el('div','min-w-0');
        txt.appendChild(el('div','text-foreground',
          fmtDT(p.before) + ' 之后 · 中断 ' + (p.gap_ms >= 3600000
            ? (p.gap_ms/3600000).toFixed(1) + ' 小时' : Math.round(p.gap_ms/60000) + ' 分钟')));
        txt.appendChild(el('div','text-muted-foreground',
          '前 ' + fmtN(p.before_n) + ' 条 / 后 ' + fmtN(p.after_n) + ' 条'));
        row.appendChild(txt);
        candBox.appendChild(row);
      });
    }
  }).catch(e=>{
    candBox.textContent = '读切分候选失败：' + (e.message || '');
  });

  tInp.onchange = ()=>{ at = inputToMs(tInp.value) || 0; invalidate(); preview.textContent = ''; };
  nInp.oninput = invalidate;

  go.onclick = async ()=>{
    const p = params();
    if(!p.at_ts){ preview.textContent = '先选一个切点'; return; }
    const same = previewed && previewed.at_ts === p.at_ts && previewed.title === p.title;
    go.disabled = true; go.style.opacity = '0.6';
    try{
      const r = await api('/api/live/' + encodeURIComponent(s.live_id) + '/split',
        {method:'POST', headers:{'Content-Type':'application/json'},
         body: JSON.stringify(Object.assign({}, p, {dry_run: !same}))});
      if(!same){
        previewed = p;
        go.textContent = '确认切分';
        clear(preview);
        preview.appendChild(el('div','text-foreground',
          '前半 ' + fmtN(r.head.records) + ' 条（' + fmtDT(r.head.start_ts) + ' → ' + fmtDT(r.head.stop_ts) + '）'));
        preview.appendChild(el('div','text-foreground',
          '后半 ' + fmtN(r.tail.records) + ' 条（' + fmtDT(r.tail.start_ts) + ' → ' + fmtDT(r.tail.stop_ts) + '）'));
        preview.appendChild(el('div','text-muted-foreground',
          '合计 ' + fmtN(r.records_total) + ' 条 · 新目录「' + r.tail.folder + '」'));
      }else{
        preview.textContent = '✓ 已切开，正在重建索引（两个场次）';
        preview.className = 'mb-3 min-h-[16px] text-[11px] text-emerald-600 dark:text-emerald-400';
        setTimeout(()=>{ close(); if(onDone) onDone(); }, 1100);
        return;
      }
    }catch(e){
      preview.textContent = '✗ ' + (e.message || '切分失败');
      preview.className = 'mb-3 min-h-[16px] text-[11px] text-destructive';
      previewed = null; go.textContent = '预览';
    }finally{
      go.disabled = false; go.style.opacity = '';
    }
  };
}

/* ---------- 整场时间偏移（挪弹幕 ts + 场次起止，可反悔） ---------- */
function openLiveShift(s, onDone){
  const mask = el('div','fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4');
  const box = el('div','w-full max-w-[560px] rounded-xl border border-border/60 bg-card p-5 shadow-xl');
  box.appendChild(el('div','mb-1 text-sm font-semibold text-foreground','整场时间偏移'));
  box.appendChild(el('div','mb-3 rounded-lg border border-border/50 bg-muted/30 px-3 py-2 text-[11px] leading-relaxed',
    (s.title || '(无标题)')));

  const now = el('div','mb-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground tabular-nums');
  now.appendChild(el('span', null, '开播 ' + fmtDT(s.start_ts)));
  now.appendChild(el('span', null, '结束 ' + fmtDT(s.stop_ts)));
  now.appendChild(el('span', null, '弹幕 ' + fmtN(s.danmakus || 0)));
  box.appendChild(now);

  box.appendChild(el('div','mb-1 text-[11px] text-muted-foreground',
    '弹幕/礼物的时间整体挪这么多（相对间隔不变）。正数往后、负数往前：'));

  let unitSec = 60;                 // 默认按分钟
  const row = el('div','flex items-center gap-2');
  const inp = el('input','h-8 w-28 rounded-lg border border-border/60 bg-background px-2 text-xs tabular-nums');
  inp.type = 'number'; inp.step = '1'; inp.placeholder = '例如 59 或 -59';
  row.appendChild(inp);
  row.appendChild(seg([['1','秒'], ['60','分钟'], ['3600','小时']], '60', k=>{ unitSec = Number(k); refresh(); }));
  const quick = el('div','flex flex-wrap items-center gap-1');
  [['-3600','-1 小时'], ['-600','-10 分'], ['-60','-1 分'],
   ['60','+1 分'], ['600','+10 分'], ['3600','+1 小时']].forEach(([sec, label])=>{
    const b = el('button','rounded border border-border/60 px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-muted', label);
    b.onclick = ()=>{
      const secs = Number(sec);
      if(Math.abs(secs) % unitSec === 0) inp.value = String(secs / unitSec);
      else { unitSec = 1; inp.value = String(secs); }      // 单位对不上就切回秒
      refresh();
    };
    quick.appendChild(b);
  });
  box.appendChild(row);
  box.appendChild(quick);

  const alsoBox = el('label','mt-3 flex items-center gap-1.5 text-[11px] text-muted-foreground');
  const also = el('input'); also.type = 'checkbox'; also.checked = true;
  alsoBox.appendChild(also);
  alsoBox.appendChild(el('span', null,
    '同时挪开播 / 结束时间（连目录名里的时间一起改）—— 整场时间偏了才勾；' +
    '只想动弹幕、场次起止保持不变就取消勾选'));
  box.appendChild(alsoBox);

  const preview = el('div','mt-3 min-h-[34px] rounded-lg border border-border/50 bg-muted/20 px-3 py-2 text-[11px] leading-relaxed tabular-nums');
  box.appendChild(preview);
  const msg = el('div','mt-2 min-h-[16px] text-[11px] text-[var(--destructive)]','');
  box.appendChild(msg);

  const deltaSec = ()=>{
    const v = Number(inp.value);
    return Number.isFinite(v) ? Math.round(v) * unitSec : 0;
  };
  function refresh(){
    const d = deltaSec();
    msg.textContent = '';
    if(!d){ preview.textContent = '输入偏移量后这里会显示调整后的时间'; return; }
    const f = ms => ms ? new Date(ms + d * 1000).toLocaleString('zh-CN', {hour12:false}) : '—';
    preview.textContent = `调整后：开播 ${f(s.start_ts)}　结束 ${f(s.stop_ts)}`
      + (also.checked ? '' : '（起止时间不动）');
  }
  inp.oninput = refresh;
  also.onchange = refresh;
  refresh();

  const bar = el('div','mt-3 flex justify-end gap-2');
  const cancel = el('button','rounded-lg border border-border/60 px-3 py-1.5 text-xs hover:bg-muted','取消');
  const dry = el('button','rounded-lg border border-border/60 px-3 py-1.5 text-xs hover:bg-muted','预演');
  const go = el('button','rounded-lg bg-[var(--primary)] px-3 py-1.5 text-xs font-medium text-[var(--primary-foreground)] disabled:opacity-40','应用偏移');
  go.disabled = true;
  inp.oninput = ()=>{ refresh(); go.disabled = !deltaSec(); };
  bar.append(cancel, dry, go);
  box.appendChild(bar);
  mask.appendChild(box);
  document.body.appendChild(mask);
  setTimeout(()=> inp.focus(), 30);

  const close = ()=>{ try{ mask.remove(); }catch(e){} };
  cancel.onclick = close;
  dismissOnMaskClick(mask, close);

  const send = async (dryRun)=>{
    const r = await api('/api/live/' + encodeURIComponent(s.live_id) + '/shift', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({seconds: deltaSec(), move_start: also.checked, dry_run: dryRun})
    });
    return r;
  };
  dry.onclick = async ()=>{
    msg.textContent = '';
    dry.disabled = true;
    try{
      const r = await send(true);
      preview.textContent = (r.text || '') + (r.rows ? '（预演，未写入）' : '');
    }catch(e){ msg.textContent = e.message || String(e); }
    dry.disabled = false;
  };
  go.onclick = async ()=>{
    go.disabled = true; go.textContent = '偏移中…';
    msg.textContent = '';
    try{
      const r = await send(false);
      close();
      alert((r.note || '已完成') + '\n\n页面会自动刷新，届时弹幕列的时间就是挪过的。');
      if(typeof onDone === 'function') onDone(r);
    }catch(e){
      msg.textContent = e.message || String(e);
      go.disabled = false; go.textContent = '应用偏移';
    }
  };
}

/* ---------- 删除整场（目录进 _backups，可恢复） ---------- */
function openLiveDelete(s, onDone){
  const mask = el('div','fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4');
  const box = el('div','w-full max-w-[520px] rounded-xl border border-border/60 bg-card p-5 shadow-xl');
  box.appendChild(el('div','mb-1 text-sm font-semibold text-destructive','删除这一场？'));
  box.appendChild(el('div','mb-3 rounded-lg border border-border/50 bg-muted/30 px-3 py-2 text-[11px] leading-relaxed',
    (s.title || '(无标题)')));
  box.appendChild(el('div','mb-3 text-[11px] leading-relaxed text-muted-foreground',
    '会把这场的目录移到 data/_backups/session_delete_<时间>/<uid>/，'
    + '同时从 state.db、录制库和检索索引里移除。文件不会被真删，'
    + '需要时把目录搬回原位、重建索引就能恢复。'));
  const rows = el('div','mb-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground tabular-nums');
  rows.appendChild(el('span', null, '弹幕 ' + fmtN(s.danmakus || 0)));
  rows.appendChild(el('span', null, '开播 ' + fmtDT(s.start_ts)));
  if(s.folder) rows.appendChild(el('span', null, '目录 ' + String(s.folder).slice(0, 18) + '…'));
  box.appendChild(rows);

  box.appendChild(el('div','mb-1 text-[11px] text-muted-foreground',
    '确认删除请把这场 live_id 原样填进去：'));
  const inp = el('input','h-8 w-full rounded-lg border border-border/60 bg-background px-2 text-xs font-mono');
  inp.placeholder = s.live_id;
  box.appendChild(inp);
  const msg = el('div','mt-2 min-h-[16px] text-[11px] text-[var(--destructive)]','');
  box.appendChild(msg);

  const bar = el('div','mt-3 flex justify-end gap-2');
  const cancel = el('button','rounded-lg border border-border/60 px-3 py-1.5 text-xs hover:bg-muted','取消');
  const go = el('button','rounded-lg bg-[var(--destructive)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40','确认删除');
  go.disabled = true;
  const sync = ()=>{ go.disabled = inp.value.trim() !== String(s.live_id); };
  inp.oninput = sync;
  inp.onkeydown = e=>{ if(e.key === 'Enter' && !go.disabled) go.click(); };
  bar.append(cancel, go);
  box.appendChild(bar);
  mask.appendChild(box);
  document.body.appendChild(mask);
  setTimeout(()=> inp.focus(), 30);

  const close = ()=>{ try{ mask.remove(); }catch(e){} };
  cancel.onclick = close;
  dismissOnMaskClick(mask, close);

  go.onclick = async ()=>{
    go.disabled = true; go.textContent = '删除中…';
    msg.textContent = '';
    try{
      const r = await api('/api/live/' + encodeURIComponent(s.live_id) + '/delete', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({confirm: inp.value.trim()})
      });
      close();
      alert('已删除「' + (r.title || s.live_id) + '」，共 ' + fmtN(r.danmakus || 0) + ' 条弹幕。\n'
        + '目录备份在：' + (r.moved_dir || r.backup_root || ''));
      if(typeof onDone === 'function') onDone(r);
    }catch(e){
      msg.textContent = e.message || String(e);
      go.disabled = false; go.textContent = '确认删除';
    }
  };
}

function openLiveMetaEditor(s, onSaved){
  const mask = el('div','fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4');
  const box = el('div','w-full max-w-[560px] rounded-xl border border-border/60 bg-card p-5 shadow-xl');
  box.appendChild(el('div','mb-1 text-sm font-semibold','修改场次信息'));
  box.appendChild(el('div','mb-4 text-[11px] leading-relaxed text-muted-foreground',
    '保存会同时写入 场次信息.json、events.parquet 的元信息列和 state.db，然后重建这一场的索引——'
    + '不是只改页面显示。弹幕数、收益是统计值，不在这里改。'));

  const field = (label, inp, hint)=>{
    const w = el('div','mb-3');
    w.appendChild(el('div','mb-1 text-[11px] text-muted-foreground', label));
    w.appendChild(inp);
    if(hint) w.appendChild(el('div','mt-1 text-[10px] text-muted-foreground/80', hint));
    return w;
  };
  const cls = 'h-8 w-full rounded-lg border border-border/60 bg-background px-2 text-xs';
  const titleInp = el('input', cls);
  titleInp.value = s.title || '';
  titleInp.placeholder = '这一场的标题';
  const startInp = el('input', cls); startInp.type = 'datetime-local';
  startInp.value = msToInput(s.start_ts);
  const stopInp = el('input', cls); stopInp.type = 'datetime-local';
  stopInp.value = msToInput(s.stop_ts);
  const coverInp = el('input', cls);
  coverInp.placeholder = 'https://...（留空则保持原样）';
  coverInp.value = s.cover_url || '';

  box.append(
    field('标题', titleInp),
    field('开播时间', startInp),
    field('结束时间', stopInp, '改完会同时影响列表排序和「时长」显示'),
    field('封面地址', coverInp, '只在本地没有「封面.jpg」时生效；想换本地封面请直接替换文件'));

  const status = el('div','mb-3 min-h-[16px] text-[11px] text-muted-foreground','');
  box.appendChild(status);

  const bar = el('div','flex justify-end gap-2');
  const cancel = el('button','rounded-lg border border-border/60 px-3 py-1.5 text-xs hover:bg-muted','取消');
  const save = el('button','rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90','保存');
  bar.append(cancel, save);
  box.appendChild(bar);
  mask.appendChild(box);
  document.body.appendChild(mask);

  const close = ()=> mask.remove();
  cancel.onclick = close;
  dismissOnMaskClick(mask, close);

  save.onclick = async ()=>{
    const body = {
      title: titleInp.value.trim(),
      start_ts: inputToMs(startInp.value),
      stop_ts: inputToMs(stopInp.value),
      cover_url: coverInp.value.trim(),
    };
    if(body.start_ts && body.stop_ts && body.stop_ts < body.start_ts){
      status.textContent = '✗ 结束时间不能早于开始时间';
      status.className = 'mb-3 min-h-[16px] text-[11px] text-destructive';
      return;
    }
    save.disabled = true; save.style.opacity = '0.6';
    status.className = 'mb-3 min-h-[16px] text-[11px] text-muted-foreground';
    status.textContent = '保存中…';
    try{
      const r = await api('/api/live/' + encodeURIComponent(s.live_id) + '/meta',
        {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
      status.textContent = '✓ 已保存' + (r.parquet ? ' · ' + r.parquet : '')
        + (r.note ? ' · ' + r.note : '');
      status.className = 'mb-3 min-h-[16px] text-[11px] text-emerald-600 dark:text-emerald-400';
      setTimeout(()=>{ close(); if(onSaved) onSaved(); }, 900);
    }catch(e){
      status.textContent = '✗ ' + (e.message || '保存失败');
      status.className = 'mb-3 min-h-[16px] text-[11px] text-destructive';
      save.disabled = false; save.style.opacity = '';
    }
  };
  titleInp.focus();
}

/* ---------- 扫码登录弹窗（对齐原版 CoreControlBilibiliTab.vue） ---------- */
function openQrLogin(onDone){
  const mask = el('div','fixed inset-0 z-50 flex items-center justify-center bg-black/60');
  const box = el('div','w-[300px] rounded-xl border border-border/60 bg-card p-5 shadow-xl');
  box.appendChild(el('div','mb-1 text-center text-sm font-semibold','扫码登录 Bilibili'));
  box.appendChild(el('div','mb-4 text-center text-[11px] text-muted-foreground','使用手机 Bilibili App 扫描二维码'));
  const imgBox = el('div','mx-auto flex h-[220px] w-[220px] items-center justify-center rounded-lg border bg-white');
  const status = el('div','mt-4 text-center text-xs text-muted-foreground','正在生成二维码…');
  const close = el('button','mt-4 w-full rounded-lg border border-border/60 py-2 text-xs hover:bg-muted','关闭');
  box.append(imgBox, status, close);
  mask.appendChild(box);
  document.body.appendChild(mask);
  let timer = null, expiredTimer = null, stopped = false;

  const finish = ()=>{
    stopped = true;
    if(timer) clearInterval(timer);
    if(expiredTimer) clearTimeout(expiredTimer);
    mask.remove();
  };
  const setExpired = ()=>{
    status.textContent = '二维码已过期，请重新打开';
    imgBox.textContent = '二维码已过期';
    if(timer) clearInterval(timer);
  };
  close.onclick = finish;
  dismissOnMaskClick(mask, finish);

  (async ()=>{
    try{
      const r = await api('/api/login/qrcode/start', {method:'POST', body:'{}'});
      if(!r.ok || !r.qr) throw new Error(r.error || '获取二维码失败');
      imgBox.innerHTML = '<img class="h-full w-full object-contain p-2" src="' + r.qr + '" alt="登录二维码">';
      status.textContent = '等待扫码…';
      expiredTimer = setTimeout(setExpired, 180000);   // 原版 3 分钟过期
      let last = '';
      timer = setInterval(async ()=>{
        if(stopped) return;
        try{
          const p = await api('/api/login/qrcode/poll', {method:'POST', body:'{}'});
          if(stopped) return;
          if(p.status !== last){
            last = p.status;
            status.textContent = p.status === 'waiting' ? '等待扫码…'
              : p.status === 'scanned' ? '已扫码，请在手机上确认'
              : p.status === 'expired' ? '二维码已过期'
              : p.status === 'confirmed' ? '登录成功，正在写入…' : '查询中…';
          }
          if(p.status === 'expired'){ setExpired(); return; }
          if(p.status === 'confirmed'){
            finish();
            if(onDone) onDone();
          }
        }catch(e){ /* 单轮失败继续轮询，原版同款 */ }
      }, 2000);   // 原版 2 秒轮询
    }catch(e){
      status.textContent = '✗ ' + (e.message || '失败');
    }
  })();
}

/* ---------- 红包统计页 ---------- */
/* 读 /api/redpacket（录制库 events type=14 聚合）：总览 + 按类型 + 每用户（各类型次数/金额）+ 每场（各类型次数/金额） */
const RP_TYPE_NAME = {0: '礼物红包', 3: '电池红包', 4: '亲密度红包'};   // 后端 rp_type 原值；新类型映射改这里即可
const rpTypeName = (t, fallbackName) => fallbackName || (RP_TYPE_NAME[t] ? RP_TYPE_NAME[t] : ('红包(' + t + ')'));   // 优先用后端 extra.rp_type_name（新类型改后端映射即可）
async function pageRedpacket(){
  document.title = '红包统计 · BiliLiveDanmakuRec';
  clear(app);
  app.appendChild(el('h1','mb-1 text-base font-semibold','红包统计'));
  app.appendChild(el('div','mb-4 text-xs leading-relaxed text-muted-foreground',
    '统计录制库里的红包事件（type=14）：每次发送的红包类型、价值、份数（人数）、发送人、时间与参与条件。'
    + '单位：¥（金瓜子/1000）。默认只统计最近 10 分钟内发的红包（走 type+ts 索引，毫秒级）；可切换时间范围。仅统计录制端 events 表。'));

  const rp = { uid:'', live:'', tab:'users', top:50, recent:600 };   // recent：只统计最近 N 秒（默认 600 = 10 分钟）
  // 筛选栏
  const bar = el('div','mb-3 flex flex-wrap items-center gap-2');
  const uidInp = el('input','h-8 w-40 rounded-lg border border-border/70 bg-background/70 px-2.5 text-xs outline-none');
  uidInp.placeholder = '指定发送人 UID（可选）';
  const liveInp = el('input','h-8 w-56 rounded-lg border border-border/70 bg-background/70 px-2.5 text-xs outline-none');
  liveInp.placeholder = '指定场次 live_key（可选）';
  const qBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-semibold hover:bg-muted','查询');
  qBtn.onclick = ()=>{ rp.uid = uidInp.value.trim(); rp.live = liveInp.value.trim(); load(); };
  [uidInp, liveInp].forEach(x=> x.onkeydown = e=>{ if(e.key === 'Enter') qBtn.onclick(); });
  // 时间窗口：只统计最近 N 秒内发的红包（走索引，毫秒级）；「全部」= recent 0（慢）
  const RANGES = [[600,'10 分钟内'],[3600,'1 小时内'],[86400,'24 小时内'],[0,'全部']];
  const rangeWrap = el('div','flex items-center gap-0.5 rounded-lg border border-border/60 bg-background/50 p-0.5');
  const paintRange = ()=>{
    [...rangeWrap.children].forEach(b=>{
      const on = Number(b.dataset.sec) === rp.recent;
      b.style.background = on ? 'var(--primary)' : '';
      b.style.color = on ? 'var(--primary-foreground)' : '';
      b.className = 'h-6.5 rounded-md px-2.5 text-xs font-medium' + (on ? '' : ' text-muted-foreground');
    });
  };
  RANGES.forEach(([sec, label])=>{
    const b = el('button','h-6.5 rounded-md px-2.5 text-xs font-medium', label);
    b.dataset.sec = String(sec);
    b.onclick = ()=>{ rp.recent = sec; paintRange(); load(); };
    rangeWrap.appendChild(b);
  });
  bar.append(rangeWrap, uidInp, liveInp, qBtn);
  paintRange();
  app.appendChild(bar);

  const summary = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  const cols = el('div','grid grid-cols-2 gap-3 sm:grid-cols-5');
  summary.appendChild(cols);
  app.appendChild(summary);

  // 按类型汇总卡片
  const typeBox = el('div','mb-3 flex flex-wrap gap-2');
  app.appendChild(typeBox);

  // Tab: 按用户 / 按场次
  const tabBar = el('div','mb-2 flex items-center gap-1');
  const tabUsers = el('button','h-7 rounded-md px-2.5 text-xs font-medium text-muted-foreground hover:bg-muted','按用户');
  const tabSess = el('button','h-7 rounded-md px-2.5 text-xs font-medium text-muted-foreground hover:bg-muted','按场次');
  const paintTabs = ()=>{
    [[tabUsers,'users'],[tabSess,'sessions']].forEach(([b,k])=>{
      if(rp.tab === k){ b.style.background='var(--primary)'; b.style.color='var(--primary-foreground)'; }
      else { b.style.background=''; b.style.color=''; }
    });
  };
  tabUsers.onclick = ()=>{ rp.tab = 'users'; paintTabs(); renderLists(); };
  tabSess.onclick = ()=>{ rp.tab = 'sessions'; paintTabs(); renderLists(); };
  tabBar.append(tabUsers, tabSess);
  app.appendChild(tabBar);

  const listBox = el('div','rounded-xl border border-border/60 bg-card/40 p-4');
  app.appendChild(listBox);

  const money = v => '¥' + Number(v || 0).toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
  let data = null;

  const typeCell = (bt)=>{
    if(!bt || typeof bt !== 'object') return '';
    const tnames = (data && data.type_names) || {};
    const parts = Object.keys(bt).map(k=>{
      const x = bt[k] || {};
      return rpTypeName(Number(k), x.name || tnames[k]) + ' ' + fmtN(x.count || 0) + '次 ' + money(x.amount || 0);
    });
    return parts.join(' · ');
  };

  const renderLists = ()=>{
    clear(listBox);
    if(!data){ listBox.appendChild(el('div','py-4 text-center text-xs text-muted-foreground','加载中…')); return; }
    const rows = rp.tab === 'users' ? (data.users || []) : (data.sessions || []);
    if(!rows.length){ listBox.appendChild(el('div','py-4 text-center text-xs text-muted-foreground','暂无红包记录')); return; }
    const head = el('div','mb-1 flex items-center gap-2 px-2 text-[11px] text-muted-foreground');
    if(rp.tab === 'users'){
      head.append(el('span','w-6','#'), el('span','min-w-0 flex-1','发送人（点击看主页）'),
        el('span','w-20 text-right','次数'), el('span','w-24 text-right','金额'),
        el('span','min-w-0 flex-1 hidden sm:block','各类型明细'));
    }else{
      head.append(el('span','w-6','#'), el('span','min-w-0 flex-1','主播 / 场次'),
        el('span','w-20 text-right','次数'), el('span','w-24 text-right','金额'),
        el('span','min-w-0 flex-1 hidden sm:block','各类型明细'));
    }
    listBox.appendChild(head);
    rows.forEach((r, i)=>{
      const row = el('div','flex flex-wrap items-center gap-2 rounded-lg px-2 py-1.5 text-xs hover:bg-muted/40');
      row.appendChild(el('span','w-6 shrink-0 text-[11px] text-muted-foreground', String(i+1)));
      if(rp.tab === 'users'){
        const nm = el('span','min-w-0 flex-1 truncate', (r.uname || ('uid ' + r.uid)));
        nm.title = 'uid ' + r.uid;
        if(r.uid){ nm.style.cursor='pointer'; nm.onclick = ()=> location.hash = '#/user/' + r.uid; }
        row.appendChild(nm);
      }else{
        const nm = el('span','min-w-0 flex-1 truncate', (r.uname || '(未知主播)') + ' · ' + (r.title || r.live_key));
        nm.title = r.live_key;
        nm.style.cursor='pointer'; nm.onclick = ()=>{ if(String(r.live_key).startsWith('live')) location.hash = '#/live/' + r.live_key; else location.hash = '#/rec/' + r.live_key; };
        row.appendChild(nm);
      }
      row.appendChild(el('span','w-20 shrink-0 text-right tabular-nums', fmtN(r.count || 0) + ' 次'));
      row.appendChild(el('span','w-24 shrink-0 text-right tabular-nums font-medium', money(r.amount || 0)));
      row.appendChild(el('span','min-w-0 flex-1 truncate text-[11px] text-muted-foreground hidden sm:block', typeCell(r.by_type)));
      listBox.appendChild(row);
    });
  };

  async function load(){
    clear(cols);
    cols.appendChild(statBlock('总次数', '…'));
    try{
      const p = new URLSearchParams();
      if(rp.uid) p.set('uid', rp.uid);
      if(rp.live) p.set('live', rp.live);
      p.set('top', String(rp.top));
      p.set('recent', String(rp.recent));
      const d = await api('/api/redpacket?' + p.toString());
      if(d.error){ clear(cols); cols.appendChild(emptyBox('读取失败：' + d.error)); data = null; renderLists(); return; }
      data = d;
      const s = d.summary || {};
      clear(cols);
      const rlabel = {600:'近10分钟', 3600:'近1小时', 86400:'近24小时', 0:'全部'}[rp.recent] || ('近'+rp.recent+'秒');
      cols.appendChild(statBlock('总次数（' + rlabel + '）', fmtN(s.count || 0)));
      cols.appendChild(statBlock('总金额', money(s.amount || 0), true));
      cols.appendChild(statBlock('发送人数', fmtN(s.senders || 0)));
      cols.appendChild(statBlock('涉及场次', fmtN(s.sessions || 0)));
      cols.appendChild(statBlock('累计人数', fmtN(s.people || 0)));
      // 按类型汇总
      clear(typeBox);
      (d.by_type || []).forEach(t=>{
        const card = el('div','flex items-center gap-2 rounded-lg border border-border/60 bg-card/40 px-3 py-1.5 text-xs');
        card.append(el('span','font-medium', rpTypeName(Number(t.type), t.name || (d.type_names || {})[String(t.type)])),
          el('span','tabular-nums text-muted-foreground', fmtN(t.count || 0) + ' 次'),
          el('span','tabular-nums font-medium text-amber-600 dark:text-amber-400', money(t.amount || 0)));
        typeBox.appendChild(card);
      });
      renderLists();
    }catch(e){
      clear(cols); cols.appendChild(emptyBox('读取失败：' + e.message));
    }
  }
  paintTabs();
  load();
}

/* ---------- 盲盒盈亏页 ---------- */
async function pageBlind(){
  clear(app);
  app.appendChild(el('h1','mb-1 text-base font-semibold','盲盒盈亏'));
  app.appendChild(el('div','mb-4 text-xs text-muted-foreground',
    '开出价值 = 主播流水口径（B 站按开出物价值结算）；实付 = 用户实际扣款；盈亏 = 开出价值 − 实付。负值=用户整体亏（平台赚）。'));

  const bs = { source:'', uid:'' };

  // 筛选栏
  const bar = el('div','mb-3 flex flex-wrap items-center gap-2');
  const mkSeg = (items, cur, pick)=>{
    const w = el('div','flex items-center gap-0.5 rounded-lg border border-border/60 bg-background/50 p-0.5');
    items.forEach(([k, label])=>{
      const b = el('button','h-6.5 rounded-md px-2.5 text-xs font-medium', label);
      if(k === cur){ b.style.background='var(--primary)'; b.style.color='var(--primary-foreground)'; }
      else b.className += ' text-muted-foreground';
      b.onclick = ()=> pick(k);
      w.appendChild(b);
    });
    return w;
  };
  const srcWrap = el('div','');
  const renderSrc = ()=>{
    clear(srcWrap);
    srcWrap.appendChild(mkSeg([['','全部'],['archive','历史'],['recorder','实时']], bs.source, k=>{
      bs.source = k; renderSrc(); load();
    }));
  };
  renderSrc();
  const uidInp = el('input','h-8 w-40 rounded-lg border border-border/70 bg-background/70 px-2.5 text-xs outline-none');
  uidInp.placeholder = '指定用户 UID（可选）';
  uidInp.onkeydown = e=>{ if(e.key === 'Enter'){ bs.uid = uidInp.value.trim(); load(); } };
  const uidBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-semibold hover:bg-muted','查询该用户');
  uidBtn.onclick = ()=>{ bs.uid = uidInp.value.trim(); load(); };
  bar.append(srcWrap, uidInp, uidBtn);
  app.appendChild(bar);

  const summary = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  const cols = el('div','grid grid-cols-2 gap-3 sm:grid-cols-4');
  summary.appendChild(cols);
  app.appendChild(summary);

  const lists = el('div','grid gap-3 lg:grid-cols-2');
  const gainBox = el('div','rounded-xl border border-border/60 bg-card/40 p-4');
  const lossBox = el('div','rounded-xl border border-border/60 bg-card/40 p-4');
  lists.append(gainBox, lossBox);
  app.appendChild(lists);

  const sessBox = el('div','mt-3 rounded-xl border border-border/60 bg-card/40 p-4');
  app.appendChild(sessBox);

  const money = v => '¥' + Number(v).toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
  const profitEl = v => {
    const s = (v > 0 ? '+' : '') + money(v);
    const c = el('span','tabular-nums font-semibold', s);
    c.style.color = v > 0 ? '#e5484d' : (v < 0 ? '#30a46c' : '');
    return c;
  };

  const renderList = (box, title, users, tip)=>{
    clear(box);
    box.appendChild(el('div','mb-2 flex items-baseline gap-2'));
    box.firstChild.append(el('span','text-sm font-semibold', title), el('span','text-[11px] text-muted-foreground', tip));
    if(!users.length){ box.appendChild(el('div','py-4 text-center text-xs text-muted-foreground','暂无数据')); return; }
    const tbl = el('div','flex flex-col gap-1');
    users.forEach((u, i)=>{
      const row = el('div','flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-muted/40');
      row.appendChild(el('span','w-5 shrink-0 text-center text-[11px] text-muted-foreground', String(i+1)));
      const nm = el('span','min-w-0 flex-1 truncate text-xs', (u.uname || ('uid ' + u.uid)));
      if(u.uid){ nm.style.cursor='pointer'; nm.onclick = ()=> location.hash = '#/user/' + u.uid; }
      row.appendChild(nm);
      row.appendChild(el('span','shrink-0 text-[11px] text-muted-foreground', u.count + ' 次'));
      row.appendChild(profitEl(u.profit));
      tbl.appendChild(row);
    });
    box.appendChild(tbl);
  };

  const renderSess = (rows)=>{
    clear(sessBox);
    sessBox.appendChild(el('div','mb-2 text-sm font-semibold','最近有盲盒的场次'));
    if(!rows.length){ sessBox.appendChild(el('div','py-4 text-center text-xs text-muted-foreground','暂无数据')); return; }
    const tbl = el('div','flex flex-col gap-1');
    rows.forEach(r=>{
      const row = el('div','flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-muted/40');
      const nm = el('span','w-32 shrink-0 truncate text-xs', r.uname || '(未知)');
      row.appendChild(nm);
      row.appendChild(el('span','min-w-0 flex-1 truncate text-[11px] text-muted-foreground', r.title || ''));
      row.appendChild(el('span','shrink-0 text-[11px] text-muted-foreground', r.count + ' 次'));
      row.appendChild(el('span','w-24 shrink-0 text-right text-[11px] text-muted-foreground', '开出 ' + money(r.gift_value)));
      row.appendChild(profitEl(r.profit));
      tbl.appendChild(row);
    });
    sessBox.appendChild(tbl);
  };

  async function load(){
    clear(cols);
    cols.appendChild(statBlock('盲盒次数', '…'));
    try{
      const p = new URLSearchParams();
      if(bs.source) p.set('source', bs.source);
      if(bs.uid) p.set('uid', bs.uid);
      p.set('top', '10');
      const d = await api('/api/blind?' + p.toString());
      if(d.error){ clear(cols); cols.appendChild(emptyBox('读取失败：' + d.error)); return; }
      const s = d.summary || {};
      clear(cols);
      cols.appendChild(statBlock('盲盒次数', fmtN(s.count || 0)));
      cols.appendChild(statBlock('涉及场次', fmtN(s.sessions || 0)));
      cols.appendChild(statBlock('开出价值', money(s.gift_value || 0)));
      const prof = el('div','stat');
      prof.appendChild(el('span','k','净盈亏'));
      prof.appendChild(profitEl(s.profit || 0));
      cols.appendChild(prof);
      renderList(gainBox, '赚得最多', d.users_gain || [], '开出价值高于实付');
      renderList(lossBox, '亏得最多', d.users_loss || [], '实付高于开出价值');
      renderSess(d.sessions || []);
    }catch(e){
      clear(cols); cols.appendChild(emptyBox('读取失败：' + e.message));
    }
  }
  load();
}

/* ---------- 参数设置页 ---------- */
async function pageSettings(){
  document.title = '参数设置 · BiliLiveDanmakuRec';
  clear(app);
  app.appendChild(el('h1','mb-1 text-base font-semibold','参数设置'));
  app.appendChild(el('div','mb-4 text-xs leading-relaxed text-muted-foreground',
    '修改的是录制端（recorder/config.json）。现在是「规则层 / 连接层」拆分架构：'
    + '规则类参数保存后自动生效（最多等一个轮询间隔，无需重启）；'
    + '连接类参数（Cookie / 代理 / 接口超时）要重启录制端才生效，'
    + '重启只断 WS 连接约 10 秒，场次不新建、弹幕不丢。'));

  let cfg = {};
  try{ cfg = await api('/api/config'); }catch(e){
    app.appendChild(emptyBox('读取配置失败：' + e.message)); return;
  }
  // 分区目录（大分区 + 子分区），给下面的树形分区选择用；拿不到就退回内置大分区名
  let AREA_TREE = [];
  try{
    const r = await api('/api/areas');
    AREA_TREE = (r && r.areas) || [];
  }catch(e){ AREA_TREE = []; }

  const inputs = {};
  const toolbar = el('div','mb-2 flex items-center justify-end gap-2');
  const groupsWrap = el('div','flex flex-col gap-3');

  // ---- 可折叠分组（手风琴：同一时间只展开一个）----
  // 参数太多（尤其四个寻播来源），全部平铺会把页面拉得很长。改为点标题展开/收起。
  // 交互约定：展开一个分组会自动收起其他分组——四个寻播来源不再同时摊开，翻起来短。
  // 只记住「当前展开的是哪一个」，下次进来恢复它；默认只展开「规则层」。
  const OPEN_KEY = 'danmakus.cfgOpen';
  let openTitle = '';
  try{
    const saved = JSON.parse(localStorage.getItem(OPEN_KEY) || '{}') || {};
    openTitle = Object.keys(saved).find(k=>saved[k]) || '';   // 兼容旧的多开记录：只取第一个
  }catch(e){ openTitle = ''; }
  const persistOpen = ()=>{
    try{ localStorage.setItem(OPEN_KEY, JSON.stringify(openTitle ? {[openTitle]: true} : {})); }catch(e){}
  };
  const groups = [];
  let curFields = null;
  const paint = (g, open)=>{
    g.open = open;
    g.body.classList.toggle('hidden', !open);
    g.arrow.textContent = open ? '▾' : '▸';
  };
  const setOpen = (g, open) => {
    if(open) groups.forEach(x=>{ if(x !== g && x.open) paint(x, false); });
    paint(g, open);
    if(open) openTitle = g.title;
    else if(openTitle === g.title) openTitle = '';
    persistOpen();
  };
  const group = (title, desc, summary = '', defOpen = false) => {
    const sec = el('section','rounded-xl border border-border/60 bg-card/40');
    const head = el('button','flex w-full items-center gap-2 px-4 py-3 text-left');
    head.type = 'button';
    const arrow = el('span','w-3 shrink-0 text-[11px] text-muted-foreground','▸');
    const t = el('span','text-sm font-semibold', title);
    const sum = el('span','ml-auto min-w-0 truncate pl-3 text-[11px] text-muted-foreground', summary);
    head.append(arrow, t, sum);
    const body = el('div','hidden border-t border-border/40 px-4 pb-4 pt-3.5');
    body.appendChild(el('p','mb-3 text-xs leading-relaxed text-muted-foreground', desc));
    const fields = el('div','grid gap-x-4 gap-y-3 sm:grid-cols-2');
    body.appendChild(fields);
    sec.append(head, body);
    groupsWrap.appendChild(sec);
    const g = { title, sec, body, arrow, open: false, sum };
    head.onclick = ()=> setOpen(g, !g.open);
    groups.push(g);
    curFields = fields;
    // 有存过展开项就只认它，否则用该分组的默认值（未存时 = 全部收起，只开规则层）
    setOpen(g, openTitle ? title === openTitle : defOpen);
    return g;
  };
  // 顶部：全部展开 / 全部收起（「全部展开」只是临时摊开方便查找，不写进记忆；
  // 之后再点任一标题就回到「只开一个」的手风琴状态）
  const mkMiniBtn = (txt, fn) => {
    const b = el('button','h-7 rounded-lg border border-border/60 px-2.5 text-[11px] text-muted-foreground hover:bg-muted', txt);
    b.type = 'button'; b.onclick = fn; return b;
  };
  toolbar.append(
    mkMiniBtn('全部展开', ()=>{ groups.forEach(g=>paint(g, true)); openTitle=''; persistOpen(); }),
    mkMiniBtn('全部收起', ()=>{ groups.forEach(g=>paint(g, false)); openTitle=''; persistOpen(); }),
  );
  app.append(toolbar, groupsWrap);

  const fmtSec = (v, dft) => {
    const n = Number(v !== undefined && v !== '' ? v : dft) || dft;
    return n % 60 === 0 ? (n / 60) + 'min' : n + 's';
  };
  const renderRows = (arr) => arr.forEach(([key, label, tip, ro])=>{
    const row = el('div','min-w-0');
    const lab = el('div','mb-1.5 flex items-baseline gap-2');
    lab.appendChild(el('span','text-xs font-medium', label));
    const def = {max_rooms:'30', poll_interval:'60', follow_ttl:'1800', timeout:'15',
                 discover_below:'100'}[key];
    if(def) lab.appendChild(el('span','text-[11px] text-muted-foreground', `默认 ${def}`));
    row.appendChild(lab);
    const inp = el('input','h-9 w-full rounded-lg border border-border/70 bg-background/70 px-3 text-sm outline-none placeholder:text-muted-foreground');
    inp.value = cfg[key] !== undefined && cfg[key] !== '' ? cfg[key] : '';
    if(def) inp.placeholder = def;
    if(ro){ inp.disabled = true; inp.className += ' opacity-50'; }
    inputs[key] = inp;
    row.appendChild(inp);
    row.appendChild(el('div','mt-1.5 text-[11px] leading-relaxed text-muted-foreground', tip));
    curFields.appendChild(row);
  });

  /* 寻播黑名单列表（discover_black_uids）：每行 uid - 昵称 - 主页链接 - 移除。
     数据来自 GET /api/blacklist；移除走 POST /api/recorder/blacklist {uid, remove:true}（立即写 config + 通知 worker 放开）。
     inputs.discover_black_uids 仍是一个隐藏 input（逗号串），保持和「保存修改」的兼容：手动新增也会写入它。 */
  const mkBlackListRow = (label, tip)=>{
    const box = el('div','cfg-span min-w-0');
    box.appendChild(el('div','mb-1.5 flex items-baseline gap-2 flex-wrap'));
    box.lastChild.append(el('span','text-xs font-medium', label),
      el('span','text-[11px] text-muted-foreground','uid · 昵称 · 主页链接 · 移除'));
    const listBox = el('div','mb-2 flex flex-col gap-1 max-h-72 overflow-auto rounded-lg border border-border/60 bg-background/40 p-2');
    box.appendChild(listBox);
    const addRow = el('div','flex flex-wrap items-center gap-2');
    const addInp = el('input','h-8 w-40 rounded-md border border-border/70 bg-background/70 px-2 text-xs outline-none');
    addInp.placeholder = '输入 UID 手动添加'; addInp.inputMode = 'numeric';
    const addBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-medium text-muted-foreground hover:bg-muted','+ 添加');
    addBtn.type = 'button';
    const refBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-medium text-muted-foreground hover:bg-muted','刷新');
    refBtn.type = 'button'; refBtn.onclick = ()=> reload();
    addRow.append(addInp, addBtn, refBtn);
    box.appendChild(addRow);
    box.appendChild(el('div','mt-1.5 text-[11px] leading-relaxed text-muted-foreground', tip));
    // 隐藏 input 承载逗号串：保存按钮仍会把它提交为 discover_black_uids
    const hidden = document.createElement('input'); hidden.type = 'hidden';
    inputs['discover_black_uids'] = hidden;
    box.appendChild(hidden);
    let cur = [];        // [{uid, uname, home}]
    let loadErr = '';
    const syncHidden = ()=>{ hidden.value = cur.map(x=>x.uid).join(','); };
    const paint = ()=>{
      clear(listBox);
      try{
      if(loadErr){
        listBox.appendChild(el('div','py-3 text-center text-xs text-destructive','读取黑名单失败：' + loadErr));
      }else if(!cur.length){
        listBox.appendChild(el('div','py-3 text-center text-xs text-muted-foreground','黑名单为空（没有被拉黑的主播）'));
      }else{
        cur.forEach(it=>{
          const row = el('div','flex items-center gap-2 rounded px-1.5 py-1 text-xs hover:bg-muted/50');
          const uidEl = el('span','w-32 shrink-0 tabular-nums text-muted-foreground', String(it.uid));
          uidEl.title = 'uid ' + it.uid;
          row.appendChild(uidEl);
          const nm = it.uname
            ? el('span','min-w-0 flex-1 truncate font-medium', it.uname)
            : el('span','min-w-0 flex-1 truncate text-muted-foreground','（本地无昵称）');
          nm.title = it.uname || ('uid ' + it.uid);
          row.appendChild(nm);
          if(it.uid){
            const lnk = a(it.home || ('https://space.bilibili.com/' + it.uid), 'shrink-0 text-info hover:underline', '主页 ↗');
            lnk.target = '_blank'; lnk.rel = 'noopener';
            lnk.title = (it.home || ('https://space.bilibili.com/' + it.uid));
            row.appendChild(lnk);
          }
          const rm = el('button','shrink-0 h-6 rounded-md border border-destructive/50 px-2 text-[11px] font-medium text-destructive hover:bg-destructive/10','移除');
          rm.type = 'button';
          rm.onclick = async ()=>{
            rm.disabled = true; rm.textContent = '移除中…';
            try{
              const r = await api('/api/recorder/blacklist', {method:'POST',
                body: JSON.stringify({uid: it.uid, remove: true})});
              if(r && r.ok){
                cur = cur.filter(x=>x.uid !== it.uid);
                syncHidden(); paint();
              }else{ alert('移除失败：' + ((r && r.error) || '未知错误')); rm.disabled = false; rm.textContent = '移除'; }
            }catch(e){ alert('移除失败：' + e.message); rm.disabled = false; rm.textContent = '移除'; }
          };
          row.appendChild(rm);
          listBox.appendChild(row);
        });
      }
      }catch(err){
        clear(listBox);
        listBox.appendChild(el('div','py-3 text-center text-xs text-destructive','渲染黑名单失败：' + (err && err.message || err)));
      }
      syncHidden();
    };
    const reload = async ()=>{
      try{
        const r = await api('/api/blacklist');
        cur = (r && r.items) || [];
        loadErr = '';
      }catch(e){ cur = []; loadErr = e.message || String(e); }
      paint();
    };
    addBtn.onclick = async ()=>{
      const v = addInp.value.trim();
      if(!/^\d+$/.test(v) || Number(v) <= 0){ addInp.focus(); return; }
      addBtn.disabled = true; addBtn.textContent = '添加中…';
      try{
        const r = await api('/api/recorder/blacklist', {method:'POST', body: JSON.stringify({uid: Number(v)})});
        if(r && r.ok){ addInp.value = ''; await reload(); }
        else alert('添加失败：' + ((r && r.error) || '未知错误'));
      }catch(e){ alert('添加失败：' + e.message); }
      addBtn.disabled = false; addBtn.textContent = '+ 添加';
    };
    addInp.onkeydown = e=>{ if(e.key === 'Enter'){ e.preventDefault(); addBtn.onclick(); } };
    listBox.appendChild(el('div','py-3 text-center text-xs text-muted-foreground','加载中…'));
    reload();
    curFields.appendChild(box);
    return box;
  };
  const renderBlackListRow = mkBlackListRow;

  // ---- 规则层（controller 每轮热载）----
  group('规则层（录哪些 / 录多少）',
    '由 controller 进程决定，保存后下一轮自动生效，WS 连接完全不受影响。',
    `最多 ${cfg.max_rooms || '∞'} 个 · 轮询 ${cfg.poll_interval || 60}s`, true);
  renderRows([
    ['max_rooms',     '最大同时录制数',  '同时录制的直播间上限，超出则等先前的下播后再开（0 = 不限制）'],
    ['poll_interval', '轮询间隔（秒）',  'controller 多久刷一次在播列表；下播检测最坏延迟 = 间隔 × 2。改完下一次循环就按新值'],
    ['follow_ttl',    '关注列表缓存（秒）', '仅单进程旧模式使用；拆分模式由 controller 每轮直接拉「关注+在播」，此项已不再读取', true],
  ]);

  // ---- 录制优先级（24h 监控固定最前、寻播固定最后；中间层自由排序）----
  group('录制优先级（谁先录 / 谁让位）',
    '24 小时监控固定最前、自动寻播固定最后；中间层可自由排序：各自定义名单、各账号关注'
    + '（「账号N关注」）。名额不够时按这个顺序从低往高砍，新开播也按这个顺序分配名额。'
    + '改完点页面底部「保存修改」生效；「录制」页顶部也有同一面板，支持 ↑↓ 即时生效和名单改名。',
    `自定义 ${(cfg.priority_order || []).length} 项 · 关注 ${cfg.follow_alive_interval || 30}s 一轮`);
  // 优先级排序 + 名单改名控件（高 → 低）：watch 固定最前 / discover 固定最后，不可移动
  {
    const wrap = el('div','cfg-span min-w-0');
    wrap.appendChild(el('div','mb-1.5 flex items-baseline gap-2',
      el('span','text-xs font-medium','优先级顺序（高 → 低）')));
    const pool = el('div','flex flex-col gap-1.5');
    wrap.appendChild(pool);
    curFields.appendChild(wrap);
    const labelOf = (t)=>{
      if(isListKind(t)) return defaultListLabel(t);   // 名单名即显示名
      if(t === 'follow') return '关注';
      if(String(t).startsWith('follow:')){
        const u = String(t).slice(7);
        const a = (cfg.accounts || []).find(x=>String(x.uid || x.id) === u);
        return (a && a.name && a.name !== u) ? (a.name + '(' + u + ')') : u;
      }
      return t;
    };
    // 已建名单（参与排序）；后端按 lists/ 目录给出，名单名即文件名
    const hasT = Object.assign({}, cfg.list_has_targets || {});
    const acctOf = (u)=> (cfg.accounts || []).find(x=>String(x.uid || x.id) === String(u));
    const acctFollowOk = (a)=> !!a && a.enabled !== false && a.cookie_set !== false && a.follow_enabled !== false;
    // 草稿顺序（高→低）：初始 = 配置值；过滤掉空名单/无效 token，再补上其它可用来源
    let ord = (Array.isArray(cfg.priority_order) ? cfg.priority_order.slice() : [])
      .filter(t => (t.startsWith('follow:') || t === 'follow' || hasT[t] === true))
      .filter(t => {
        if(!String(t).startsWith('follow:')) return true;
        const a = acctOf(String(t).slice(7));
        return !a || acctFollowOk(a);
      });
    // 参与关注录制的账号（开关在下方「账号列表」里；不勾就只当扩容账号）
    (cfg.accounts || []).forEach(a=>{
      if(!acctFollowOk(a)) return;
      const t = 'follow:' + (a.uid || a.id);
      if(!ord.includes(t)) ord.push(t);
    });
    Object.keys(hasT).filter(t=>hasT[t]).sort(listKindSort).forEach(t=>{ if(!ord.includes(t)) ord.push(t); });
    if(ord.includes('follow')) ord = ord.filter(t=>t !== 'follow');
    // 去重
    const uniq = [];
    ord.forEach(t=>{ if(typeof t === 'string' && !uniq.includes(t)) uniq.push(t); });
    ord = uniq;
    const paint = ()=>{
      clear(pool);
      // 固定最前：24h 监控
      const top = el('div','flex items-center gap-2 rounded-lg border border-border/70 bg-amber-500/10 px-3 py-2 text-xs');
      top.appendChild(el('span','font-semibold','24 小时监控'));
      top.appendChild(el('span','text-[11px] text-muted-foreground','固定最高'));
      pool.appendChild(top);
      ord.forEach((t, idx)=>{
        const row = el('div','flex items-center gap-2 rounded-lg border border-border/70 bg-background/60 px-3 py-2 text-xs');
        row.appendChild(el('span','w-5 text-center text-[11px] text-muted-foreground', String(idx + 1)));
        row.appendChild(el('span','font-medium', labelOf(t)));
        const up = el('button','h-6 w-7 rounded-md border border-border/60 text-[11px] text-muted-foreground hover:bg-muted','↑');
        const dn = el('button','h-6 w-7 rounded-md border border-border/60 text-[11px] text-muted-foreground hover:bg-muted','↓');
        up.type = 'button'; dn.type = 'button';
        up.disabled = idx === 0; dn.disabled = idx === ord.length - 1;
        if(up.disabled) up.className += ' opacity-30';
        if(dn.disabled) dn.className += ' opacity-30';
        up.onclick = ()=>{ if(idx > 0){ [ord[idx-1], ord[idx]] = [ord[idx], ord[idx-1]]; paint(); } };
        dn.onclick = ()=>{ if(idx < ord.length - 1){ [ord[idx+1], ord[idx]] = [ord[idx], ord[idx+1]]; paint(); } };
        row.append(up, dn);
        pool.appendChild(row);
      });
      // 固定最后：自动寻播
      const bot = el('div','flex items-center gap-2 rounded-lg border border-border/70 bg-violet-500/10 px-3 py-2 text-xs');
      bot.appendChild(el('span','font-semibold','自动寻播'));
      bot.appendChild(el('span','text-[11px] text-muted-foreground','固定最低'));
      pool.appendChild(bot);
    };
    paint();
    // 名单改名已移到「录制」页（名单卡 / 优先级面板），改名 = 重命名文件，走 /api/list/rename。
    inputs.__priority_order = {get value(){ return JSON.stringify(ord); }};
  }
  // 每个已建名单各自的查询间隔（默认 60 秒）；未建的名单不显示
  const hasTAll = Object.assign({}, cfg.list_has_targets || {});
  const listIntervalRows = Object.keys(hasTAll)
    .filter(k=>hasTAll[k] === true && isListKind(k)).sort(listKindSort)
    .map(k=>[k + '_alive_interval', '名单「' + k + '」查询间隔（秒）',
             '默认 60。这份名单多久批量查一次在播状态。']);
  if(listIntervalRows.length) renderRows(listIntervalRows);

  // ---- 主动寻播（全局默认）----
  group('主动寻播（自动找新直播间录制）',
    '当「正在录制人数」低于寻播下限时，自动按下面的四类来源找候选直播间，'
    + '补到下限就停；max_rooms 仍是最多录多少的硬上限。'
    + '这一段的词表是全局默认，各来源可以单独覆盖（留空 = 用这里的）。'
    + '全部属于规则层，保存后下一轮自动生效。',
    `寻播 ${String(cfg.discover) === '1' ? '开' : '关'} · 下限 ${cfg.discover_below || 0}`
    + ` · 来源 ${cfg.disc_src || '仅全站推荐'}`);
  // 目录拿不到时的兜底：只有 14 个大分区名（子分区不可选，但页面不坏）
  const AREAS = ['虚拟主播','电台','绘画','生活','大事件','单机游戏','购物',
                 '互动玩法','聊天室','赛事','手游','网游','娱乐','知识'];

  // ---- 树形分区选择 ----
  // 交互约定：
  //   · 勾「主分区」= 整个分区（含全部子分区），子项自动勾上并置灰，但**不自动展开**
  //   · 取消主分区 → 子分区恢复可选
  //   · 勾某个子分区 → 主分区自动让位（存的是子分区名），主分区显示半选
  //   · 子分区默认全部收起；点 ▸ 展开一个，同组其他分区自动收起（手风琴），
  //     不然 14 个大分区一摊开就是一屏，很难翻
  // 存盘格式不变：逗号分隔的分区名（后端 _area_hit / _resolve_areas 都按名字匹配）
  const mkAreaPicker = (key) => {
    const wrap = el('div','rounded-lg border border-border/70 bg-background/70 p-2');
    wrap.dataset.pickerKey = key;          // 便于排查/自动化测试定位
    const box = el('div','max-h-56 overflow-auto pr-1 text-xs');
    const hidden = document.createElement('input');
    hidden.type = 'hidden';
    hidden.dataset.key = key;
    const sel = new Set(String(cfg[key] || '').split(',').map(s=>s.trim()).filter(Boolean));
    const nodes = [];
    const known = new Set();
    const sync = ()=>{ hidden.value = Array.from(sel).join(','); };
    const mkRow = (value, label, cls) => {
      const lab = el('label', cls || 'flex cursor-pointer items-center gap-1.5');
      const cb = document.createElement('input');
      cb.type = 'checkbox'; cb.value = value; cb.className = 'accent-current';
      lab.append(cb, el('span','', label));
      return { lab, cb };
    };
    const tree = (AREA_TREE && AREA_TREE.length)
      ? AREA_TREE
      : AREAS.map(n=>({ id: 0, name: n, subs: [] }));
    const expanders = [];        // 每个主分区的展开器，用于「展开一个、收起其他」
    const setExpand = (i, open)=>{
      if(open) expanders.forEach((f, j)=>{ if(j !== i) f(false); });
      expanders[i](open);
    };
    tree.forEach((node, idx)=>{
      known.add(node.name);
      const block = el('div','py-0.5');
      const head = el('div','flex items-center gap-1');
      const arrow = el('button','w-4 shrink-0 text-[10px] text-muted-foreground','▸');
      arrow.type = 'button';
      const { lab, cb } = mkRow(node.name, node.name, 'flex flex-1 cursor-pointer items-center gap-1.5');
      const cnt = el('span','ml-auto shrink-0 text-[10px] text-muted-foreground',
                     (node.subs && node.subs.length) ? node.subs.length + ' 个子分区' : '');
      head.append(arrow, lab, cnt);
      const kidsBox = el('div','hidden pl-6');
      const kids = [];
      // 收起状态下也能看出选了多少：全选 / 已选 m/n / 未选
      const refreshCnt = ()=>{
        if(!(node.subs && node.subs.length)) return;
        const n = node.subs.length, m = kids.filter(k=>k.checked).length;
        cnt.textContent = cb.checked ? `全选 ${n} 个`
                        : m ? `已选 ${m}/${n}`
                        : `${n} 个子分区`;
      };
      const expand = (open)=>{
        kidsBox.classList.toggle('hidden', !open);
        arrow.textContent = open ? '▾' : '▸';
      };
      expanders[idx] = expand;
      arrow.onclick = (e)=>{ e.preventDefault(); setExpand(idx, kidsBox.classList.contains('hidden')); };
      (node.subs || []).forEach(s=>{
        known.add(s.name);
        const { lab: klab, cb: kcb } = mkRow(s.name, s.name,
          'flex cursor-pointer items-center gap-1.5 py-0.5 text-muted-foreground');
        kcb.checked = sel.has(s.name);
        kcb.onchange = ()=>{
          if(kcb.checked){
            // 子分区与主分区同名（实测「购物/购物」就是这样）：等价于勾主分区，
            // 走父级逻辑，避免出现「父级没勾、值是父级名」的不一致状态
            if(s.name === node.name){
              cb.checked = true;
              cb.onchange();
              return;
            }
            if(sel.delete(node.name)) cb.checked = false;   // 细选子分区 → 父级让位
            sel.add(s.name);
          }else{
            sel.delete(s.name);
          }
          syncIndeterminate();
          sync();
          refreshCnt();
        };
        kids.push(kcb);
        kidsBox.appendChild(klab);
      });
      cb.checked = sel.has(node.name);
      cb.onchange = ()=>{
        if(cb.checked){
          // 勾父级 = 整个分区：子项全部勾上并置灰，但不展开（展开交给 ▸ 按钮，
          // 一次只展开一个分区，免得勾几个分区就把列表拉得很长）。
          // 注意顺序：先清子项的值、再写入父级名——「购物」的子分区里有一个同名
          // 「购物」，先加再删会被自己清掉（这正是"勾了购物却保存不上"的根因）。
          kids.forEach(k=>{ k.checked = true; k.disabled = true; sel.delete(k.value); });
          sel.add(node.name);
        }else{
          sel.delete(node.name);
          kids.forEach(k=>{ k.checked = false; k.disabled = false; });
        }
        syncIndeterminate();
        sync();
        refreshCnt();
      };
      block.append(head, kidsBox);
      box.appendChild(block);
      nodes.push({ node, cb, kids, expand, refreshCnt });
    });
    const syncIndeterminate = ()=>{
      nodes.forEach(({ cb, kids })=>{
        cb.indeterminate = !cb.checked && kids.some(k=>k.checked);
      });
    };
    // 初始化：父级已选 → 子项置灰勾上，但默认全部收起（要看子项点 ▸）
    nodes.forEach(({ node, cb, kids, refreshCnt })=>{
      if(cb.checked){
        // 同样先清子项再落父级名（购物/购物 同名时不能被自己的子项清掉）
        kids.forEach(k=>{ k.checked = true; k.disabled = true; sel.delete(k.value); });
        sel.add(node.name);
      }
      refreshCnt();
    });
    // 目录外的旧值（已下线分区/手填的子分区名或 ID）单列一块保留，别静默丢掉
    const extra = Array.from(sel).filter(v=>!known.has(v));
    if(extra.length){
      box.appendChild(el('div','my-1 border-t border-border/40 pt-1 text-[10px] text-muted-foreground','目录外的旧值（保留）'));
      extra.forEach(v=>{
        const { lab, cb } = mkRow(v, v, 'flex cursor-pointer items-center gap-1.5 py-0.5');
        cb.checked = true;
        cb.onchange = ()=>{ if(cb.checked) sel.add(v); else sel.delete(v); sync(); };
        box.appendChild(lab);
      });
    }
    wrap.appendChild(box);
    wrap.appendChild(hidden);
    syncIndeterminate();
    sync();
    return { el: wrap, input: hidden };
  };

  const renderCfgRow = (key, label, tip) => {
    const isArea = /_?areas$/.test(key);
    const row = el('div', isArea ? 'cfg-span min-w-0' : 'min-w-0');
    row.appendChild(el('div','mb-1.5 text-xs font-medium', label));
    if(isArea){
      const picker = mkAreaPicker(key);
      row.appendChild(picker.el);
      row.appendChild(el('div','mt-1.5 text-[11px] leading-relaxed text-muted-foreground', tip));
      inputs[key] = picker.input;      // 隐藏 input 承载逗号串，保存逻辑不用改
      curFields.appendChild(row);
      return;
    }
    const inp = el('input','h-9 w-full rounded-lg border border-border/70 bg-background/70 px-3 text-sm outline-none placeholder:text-muted-foreground');
    inp.value = cfg[key] !== undefined && cfg[key] !== '' ? cfg[key] : '';
    if(key === 'discover') inp.placeholder = '1 = 开启（默认关闭）';
    if(key === 'discover_below') inp.placeholder = '100（0 = 补到最大同时录制数）';
    inputs[key] = inp;
    row.appendChild(inp);
    row.appendChild(el('div','mt-1.5 text-[11px] leading-relaxed text-muted-foreground', tip));
    curFields.appendChild(row);
  };
  const dFields = [
    ['discover',                '开启主动寻播',        '填 1 开启，0 或留空关闭；默认关闭'],
    ['discover_below',          '寻播启动下限（人）',  '正在录制人数低于这个数才启动寻播，补到它就停；留空/0 = 旧行为（补到最大同时录制数）。建议 100，给关注主播留余量'],
    ['discover_after_follow',   '关注优先（录完关注再寻播）', '1 = 在播的关注房全部开录后才补寻播（默认）；0 = 不等，立即补。worker 按 6 个/轮建连，等一会儿能避免寻播房抢名额'],
    ['follow_wait_timeout',     '关注等待上限（秒）',  '个别关注房可能一直开不起来（年龄限制/频道锁定），等超过这个时间就放行寻播；默认 120'],
    ['disc_src',                '启用的寻播来源',      '逗号分隔，可选 search,area_latest,area_rec,rec；按这里的顺序参与调度。留空 = 只翻全站随机推荐'],
    ['discover_title_kw',       '优先房间名关键词',    '全局默认，逗号分隔，命中加分优先；各来源可覆盖'],
    ['discover_black_title_kw', '黑名单房间名关键词',  '全局默认，逗号分隔，命中直接跳过；各来源可覆盖'],
    ['discover_black_uname_kw', '黑名单主播名关键词',  '全局默认，逗号分隔，命中直接跳过；各来源可覆盖'],
    ['discover_areas',          '优先分区',            '勾主分区 = 整个分区（含全部子分区，子项自动勾上、默认收起，点 ▸ 展开）；也可只勾子分区。命中加分优先，不选 = 不筛'],
    ['discover_black_areas',    '黑名单分区',          '勾主分区 = 整个分区（含全部子分区，子项自动勾上、默认收起）；命中直接跳过；各来源可覆盖'],
    ['discover_black_uids',     '黑名单主播 uid',      '逗号分隔数字，命中直接跳过（全局，各来源共用）'],
    ['discover_interval',       '默认轮询间隔（秒）',  '各来源「一轮走完到下轮开始」的默认值，来源没单独配 round 时用它；默认 300（5 分钟）'],
    ['discover_idle_timeout',   '闲置断开（秒）',      '寻播房连续这么久没有任何互动就主动断开腾名额；默认 600（10 分钟），填 0 关闭。只作用于寻播房，关注主播不踢'],
    ['discover_cooldown',       '冷却时间（秒）',      '被断开/让位的寻播房在这段时间内即使又被寻播到也不重录，防抖动；默认 600（10 分钟），填 0 关闭'],
  ];
  dFields.forEach(([key, label, tip])=>{
    if(key === 'discover_black_uids'){ renderBlackListRow(label, tip); return; }
    renderCfgRow(key, label, tip);
  });

  // ---- 四类寻播来源（各自独立调度 + 独立词表）----
  const SRC_GROUPS = [
    { src:'search', title:'寻播来源①：主动搜索房间名关键词',
      tip:'逐个关键词搜 B 站「直播」分类；词与词之间间隔 gap 秒，一轮走完等 round 秒再从头。',
      item:['disc_search_kw','搜索关键词','逗号分隔，逐个搜索；留空 = 该来源不跑'] },
    { src:'area_latest', title:'寻播来源②：指定分区最新开播',
      tip:'逐个分区捞「最新开播」；分区与分区之间间隔 gap 秒，一轮走完等 round 秒再从头。',
      item:['disc_area_latest_areas','指定分区','勾主分区 = 整个分区（含全部子分区，子项自动勾上、默认收起），也可只勾子分区；按顺序逐个去捞；留空 = 该来源不跑'] },
    { src:'area_rec', title:'寻播来源③：指定分区推荐直播',
      tip:'逐个分区捞「推荐直播」；分区与分区之间间隔 gap 秒，一轮走完等 round 秒再从头。',
      item:['disc_area_rec_areas','指定分区','勾主分区 = 整个分区（含全部子分区，子项自动勾上、默认收起），也可只勾子分区；按顺序逐个去捞；留空 = 该来源不跑'] },
    { src:'rec', title:'寻播来源④：全站直播随机推荐',
      tip:'翻全站推荐流；页与页之间间隔 gap 秒，一轮翻完等 round 秒再从第 1 页开始。',
      item:['disc_rec_pages','每轮翻几页','从第 1 页翻到这个页数，默认 6；留空 = 默认 6'] },
  ];
  SRC_GROUPS.forEach(g=>{
    const itemVal = cfg[g.item[0]];
    let sum;
    if(g.src === 'search'){
      const n = String(itemVal || '').split(',').filter(s=>s.trim()).length;
      sum = n ? `关键词 ${n} 个` : '关键词未配置（该来源不跑）';
    }else if(g.src === 'rec'){
      sum = `${itemVal || 6} 页`;
    }else{
      sum = itemVal ? `分区 ${itemVal}` : '未配置分区（该来源不跑）';
    }
    sum += ' · ' + fmtSec(cfg['disc_'+g.src+'_gap'], 30) + ' / ' + fmtSec(cfg['disc_'+g.src+'_round'], 300);
    const ok = ['title_kw','black_uname_kw','black_title_kw']
      .concat((g.src === 'search' || g.src === 'rec') ? ['black_areas'] : []);
    const overrides = ok.filter(k=>String(cfg['disc_'+g.src+'_'+k] || '').trim()).length;
    sum += overrides ? ` · 覆盖 ${overrides} 项` : ' · 词表继承全局';
    group(g.title, g.tip + '下面的优先/黑名单词留空 = 继承上面「主动寻播」里的全局词表。', sum);
    renderCfgRow(...g.item);
    renderCfgRow('disc_'+g.src+'_gap', '条目间隔（秒）', '同一来源两个关键词/分区/页码之间至少间隔多久，默认 30');
    renderCfgRow('disc_'+g.src+'_round', '轮询间隔（秒）', '一轮走完到下轮开始的间隔，默认 300（5 分钟）');
    const fRows = [
      ['title_kw','优先房间名','逗号分隔，命中加分；留空 = 全局'],
      ['black_uname_kw','黑名单主播名','命中直接跳过；留空 = 全局'],
      ['black_title_kw','黑名单房间名','命中直接跳过；留空 = 全局'],
    ];
    // 分区来源本来就在指定分区里捞，黑名单分区只对全站来源有意义
    if(g.src === 'search' || g.src === 'rec')
      fRows.push(['black_areas','黑名单分区','勾主分区含全部子分区；留空 = 全局']);
    fRows.forEach(([k,l,t])=>renderCfgRow('disc_'+g.src+'_'+k, l, t));
  });

  // ---- 连接层（worker 建 WS 时读，改完必须重启录制端）----
  group('连接层（WS 连接 / 鉴权）',
    '由 worker 进程在建立连接和拉接口时读取，改完必须重启录制端才生效。'
    + '重启方式：网页「重启录制」，或双击 recorder/启动整套.bat。'
    + '现有场次会用同一个 live_key 重连，不新建场次、弹幕不丢。',
    `代理 ${cfg.proxy || '直连'} · 超时 ${cfg.timeout || 15}s`);
  renderRows([
    ['timeout', '接口超时（秒）',  'B 站接口请求超时；也影响开房时拉标题/封面'],
    ['proxy',   '代理',           '如 http://127.0.0.1:7897；留空为直连'],
  ]);

  // ---- 多账号（一个账号最多 100 并发，用多个号突破单号上限）----
  const acctWrap = el('div','cfg-span min-w-0');
  acctWrap.appendChild(el('div','mb-1.5 text-xs font-medium', '账号列表（多账号）'));
  acctWrap.appendChild(el('div','mb-2 text-[11px] leading-relaxed text-muted-foreground',
    '账号用 B 站 UID 作为唯一标识（数字），备注名只是展示用。每个账号各自独立连接/节流/熔断；'
    + '单账号最多 100 并发。增删账号、改开关保存后录制端下一轮热加载生效，现有连接不动，新开房间按新表选号。'
    + '「参与关注录制」勾上 = 该账号的关注列表作为一个录制来源进入录制优先级；不勾 = 只当扩容账号用。'
    + 'Cookie 留空表示沿用原值，粘贴整段 Cookie 会自动识别 UID。'));
  const acctBox = el('div','flex flex-col gap-2');
  acctWrap.appendChild(acctBox);
  const acctAdd = el('button','self-start rounded-lg border border-border/60 px-3 py-1.5 text-xs font-semibold hover:bg-muted','+ 添加账号');
  acctAdd.type = 'button';
  acctWrap.appendChild(acctAdd);
  curFields.appendChild(acctWrap);

  // 当前账号草稿：{uid, orig_uid, name, cookie(新输入的完整值或空), cookie_set, cookie_hint,
  //              max_rooms, enabled, follow_enabled}
  let acctRows = (cfg.accounts || []).map(a=>{
    const u = a.uid || a.id || '';
    return {
      uid: u, orig_uid: u,
      name: (a.name && a.name !== u) ? a.name : '',
      cookie: '', cookie_set: !!a.cookie_set,
      cookie_hint: a.cookie_hint || '', max_rooms: a.max_rooms,
      enabled: a.enabled !== false, follow_enabled: a.follow_enabled !== false,
    };
  });
  const paintAccts = ()=>{
    clear(acctBox);
    acctRows.forEach((a, idx)=>{
      const row = el('div','rounded-lg border border-border/70 bg-background/60 p-3');
      const r1 = el('div','flex flex-wrap items-center gap-2');
      const uidInp = el('input','h-8 w-32 rounded-md border border-border/70 bg-background/70 px-2 text-xs outline-none');
      uidInp.value = a.uid; uidInp.placeholder = 'B 站 UID'; uidInp.inputMode = 'numeric';
      uidInp.title = '该账号的 B 站 UID（数字）；粘贴 Cookie 会自动识别';
      const nmInp = el('input','h-8 w-32 rounded-md border border-border/70 bg-background/70 px-2 text-xs outline-none');
      nmInp.value = a.name; nmInp.placeholder = '备注名（可选）';
      const limInp = el('input','h-8 w-20 rounded-md border border-border/70 bg-background/70 px-2 text-xs outline-none');
      limInp.type = 'number'; limInp.min = 0; limInp.value = a.max_rooms;
      limInp.title = '该账号并发上限（B 站单号最多 100）';
      const enLab = el('label','flex cursor-pointer items-center gap-1 text-xs');
      const enCb = document.createElement('input'); enCb.type = 'checkbox'; enCb.checked = a.enabled; enCb.className = 'accent-current';
      enLab.append(enCb, el('span','','启用'));
      const folLab = el('label','flex cursor-pointer items-center gap-1 text-xs');
      folLab.title = '勾上：该账号的关注列表作为录制来源，出现在「录制优先级」里；不勾：只当并发容量用，不爬它的关注';
      const folCb = document.createElement('input'); folCb.type = 'checkbox'; folCb.checked = a.follow_enabled; folCb.className = 'accent-current';
      folLab.append(folCb, el('span','','参与关注录制'));
      const delBtn = el('button','ml-auto h-8 rounded-lg border border-border/60 px-2.5 text-[11px] text-muted-foreground hover:bg-muted','删除');
      delBtn.type = 'button';
      r1.append(uidInp, nmInp, limInp, enLab, folLab, delBtn);
      const r2 = el('div','mt-2 flex items-center gap-2');
      const ckInp = el('textarea','h-14 flex-1 rounded-md border border-border/70 bg-background/70 px-2 py-1 text-xs outline-none');
      ckInp.placeholder = a.cookie_set ? ('已设置（' + (a.cookie_hint || '已保存') + '）留空保持不变') : '粘贴该账号 B 站 Cookie（整段，可自动识别 UID）';
      const st = el('span','text-[11px] text-muted-foreground', a.cookie_set ? '已设置' : '未设置');
      r2.append(ckInp, st);
      uidInp.oninput = ()=>{ a.uid = uidInp.value.trim(); };
      nmInp.oninput = ()=>{ a.name = nmInp.value; };
      limInp.oninput = ()=>{ a.max_rooms = limInp.value; };
      enCb.onchange = ()=>{ a.enabled = enCb.checked; };
      folCb.onchange = ()=>{ a.follow_enabled = folCb.checked; };
      ckInp.oninput = ()=>{
        a.cookie = ckInp.value.trim();
        // 粘贴 Cookie 时顺手识别 DedeUserID 填入 UID（用户还没手填时）
        const m = /(?:^|;\s*)DedeUserID\s*=\s*(\d+)/.exec(a.cookie);
        if(m && !uidInp.value.trim()){ a.uid = m[1]; uidInp.value = m[1]; }
      };
      delBtn.onclick = ()=>{ acctRows.splice(idx, 1); paintAccts(); };
      row.append(r1, r2);
      acctBox.appendChild(row);
    });
    if(!acctRows.length){
      acctBox.appendChild(el('div','text-[11px] text-muted-foreground','没有账号配置（将回退到下方单 Cookie 方式）'));
    }
  };
  paintAccts();
  acctAdd.onclick = ()=>{
    acctRows.push({uid: '', orig_uid: '', name: '', cookie: '', cookie_set: false,
                   cookie_hint: '', max_rooms: 100, enabled: true, follow_enabled: false});
    paintAccts();
  };

  // cookie 单独处理（单账号旧式：仅在未启用多账号时使用）
  const rowCk = el('div','cfg-span min-w-0');
  rowCk.appendChild(el('div','mb-1.5 text-xs font-medium', 'Cookie（单账号回退）' + (cfg.cookie_set ? '（已设置）' : '（未设置）')));
  const ckInp = el('textarea','h-20 w-full rounded-lg border border-border/70 bg-background/70 px-3 py-2 text-sm outline-none placeholder:text-muted-foreground');
  ckInp.placeholder = cfg.cookie_set ? '已设置（不回显）。粘贴新值可覆盖，留空保持不变。' : '粘贴 B 站登录 Cookie（整段）。';
  inputs.cookie = ckInp;
  rowCk.appendChild(ckInp);
  rowCk.appendChild(el('div','mt-1.5 text-[11px] leading-relaxed text-muted-foreground', '录制失效（开播列表为空/401）时更新；改完需重启录制端。注意隐私，不要截图外传。'));
  // 扫码登录（原版 danmakus-client 同款）：扫码后自动写 cookie + refresh_token，并持续续期
  const loginInfo = cfg.login || {};
  const loginRow = el('div','mt-3 flex flex-wrap items-center gap-2');
  const scanBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-semibold hover:bg-muted','扫码登录 B 站');
  const refreshBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-semibold hover:bg-muted','立即续期 Cookie');
  const loginTip = el('span','text-[11px] text-muted-foreground',
    loginInfo.logged_in
      ? '已登录' + (loginInfo.has_refresh_token ? '（含自动续期凭证）' : '') + (loginInfo.updated_at ? ' · ' + new Date(loginInfo.updated_at*1000).toLocaleString('zh-CN') : '')
      : '未登录（可扫码，免手动粘贴 Cookie）');
  scanBtn.onclick = ()=> openQrLogin(()=>{ loginTip.textContent = '✓ 已登录并写入 Cookie'; });
  refreshBtn.onclick = async ()=>{
    refreshBtn.disabled = true;
    try{
      const r = await api('/api/login/refresh', {method:'POST', body:'{}'});
      loginTip.textContent = r.ok ? ('✓ ' + (r.reason === 'refreshed' ? '已续期新 Cookie' : 'Cookie 仍有效')) : ('✗ ' + (r.error || r.reason || '续期失败'));
    }catch(e){ loginTip.textContent = '✗ ' + e.message; }
    refreshBtn.disabled = false;
  };
  loginRow.append(scanBtn, refreshBtn, loginTip);
  rowCk.appendChild(loginRow);
  curFields.appendChild(rowCk);          // Cookie 属于「连接层」分组，随组折叠

  const save = el('button','h-9 rounded-lg bg-primary px-4 text-sm font-semibold text-primary-foreground hover:opacity-90','保存修改');
  const hint = el('span','text-xs text-muted-foreground');
  save.onclick = async ()=>{
    const body = {};
    Object.keys(inputs).forEach((key)=>{
      if(key === 'cookie') return;
      // __ 开头是前端内部辅助字段（__priority_order 等），由下面专门代码转成正式字段，
      // 不能原样上送，否则后端白名单会判为「未被接受」并弹警告。
      if(key.startsWith('__')) return;
      const inp = inputs[key];
      if(!inp) return;
      let v = '';
      if(inp.tagName === 'SELECT' && inp.multiple)
        v = Array.from(inp.selectedOptions).map(o=>o.value).join(',');
      else
        v = inp.value.trim();
      // 新寻播字段允许清空（空 = 继承全局 / 该来源不跑），其余空值不上送
      if(v !== '' || key.startsWith('disc_')) body[key] = v;
    });
    const ck = inputs.cookie.value.trim();
    if(ck && !ck.startsWith('••')) body.cookie = ck;
    // 录制优先级（自由排序）整体提交
    if(inputs.__priority_order){
      try{ body.priority_order = JSON.parse(inputs.__priority_order.value); }catch(e){}
    }
    // 多账号：账号列表整体提交（uid = B站 UID；cookie 留空 = 沿用原值；orig_uid 用于改 UID 时保住旧 cookie）
    body.accounts = acctRows.map(a=>({
      uid: String(a.uid || '').trim(), orig_uid: String(a.orig_uid || '').trim(),
      name: String(a.name || '').trim(), cookie: String(a.cookie || '').trim(),
      max_rooms: Number(a.max_rooms || 0), enabled: !!a.enabled,
      follow_enabled: !!a.follow_enabled,
    }));
    save.disabled = true;
    hint.className = 'text-xs text-muted-foreground';
    hint.textContent = '保存中…';
    try{
      const r = await api('/api/config', {method:'POST', body: JSON.stringify(body)});
      if(r.ok){
        hint.textContent = '✓ 已保存：' + (r.changed || []).join(', ')
          + (r.note ? '　' + r.note : '')
          + (r.dropped && r.dropped.length ? '　⚠️ 未被接受：' + r.dropped.join(', ') : '');
        if((r.restart_required || []).length)
          hint.className = 'text-xs text-amber-600';
      }
      else hint.textContent = '✗ ' + (r.error || '失败');
    }catch(e){ hint.textContent = '✗ ' + e.message; }
    save.disabled = false;
  };
  const bar = el('div','sticky bottom-0 z-10 mt-4 flex flex-wrap items-center gap-3 rounded-xl border border-border/60 bg-card/90 p-3');
  bar.append(save, hint);
  app.appendChild(bar);
}

/* ---------- 用户页 ---------- */
/* ---------- 查人：某个人在所有直播间的互动 ---------- */
const ust = {uid:'', types:[], page:0, pageSize:100, total:0, order:'desc', mergeSessions:true,
             loading:false, head:null, list:null, pager:null, topBox:null, filterBar:null,
             items:[], stats:{}};

async function pageUser(uid){
  CUR_Q = '';
  Object.assign(ust, {uid:String(uid || ''), types:[], page:0, total:0,
                      loading:false, items:[]});
  clear(app);

  // 换人入口：任何地方输 UID 都能到这儿
  const bar = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  const form = el('div','flex flex-wrap items-center gap-2');
  const inp = el('input','h-10 w-full max-w-xs rounded-lg border border-border/70 bg-background/70 px-3 text-sm outline-none placeholder:text-muted-foreground');
  inp.placeholder = '输入 UID，查这个人在所有直播间的互动';
  inp.value = uid || '';
  const go = el('button','h-10 shrink-0 rounded-lg bg-primary px-4 text-xs font-semibold text-primary-foreground hover:opacity-90','查询');
  const submit = ()=>{
    const v = inp.value.trim();
    if(!/^\d{3,}$/.test(v)){ inp.focus(); return; }
    if(String(v) === String(ust.uid)) loadActivity(0);
    else location.hash = '#/user/' + v;
  };
  go.onclick = submit;
  inp.onkeydown = e=>{ if(e.key === 'Enter') submit(); };
  form.append(inp, go);
  bar.appendChild(form);
  bar.appendChild(el('div','mt-2 text-[11px] text-muted-foreground',
    '范围：弹幕 / 礼物 / 舰长 / 醒目留言 / 进场，跨全部已归档场次。数据取自检索索引，刚归档的场次需「重建索引」后才会出现。'));
  app.appendChild(bar);

  if(!uid) return;

  const head = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  head.appendChild(el('div','py-6 text-center text-sm text-muted-foreground','查询中…'));
  app.appendChild(head);
  // 这个人的盲盒盈亏（单独异步加载，不拖慢互动列表）
  const blindBox = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  blindBox.style.display = 'none';
  app.appendChild(blindBox);
  loadUserBlind(String(uid), blindBox);
  // 这个人的红包（单独异步加载，不拖慢互动列表）
  const redpacketBox = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  redpacketBox.style.display = 'none';
  app.appendChild(redpacketBox);
  loadUserRedpacket(String(uid), redpacketBox);
  // 互动次数前十的主播条形榜（loadActivity 首屏时随统计一起刷新）
  const topBox = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  topBox.style.display = 'none';
  app.appendChild(topBox);
  const filterBar = el('div','mb-2');
  app.appendChild(filterBar);
  const list = el('div','flex flex-col gap-2');
  app.appendChild(list);
  const pager = el('div','mx-auto mt-2 mb-4 flex items-center gap-1.5 text-xs text-muted-foreground');
  app.appendChild(pager);
  Object.assign(ust, {head, topBox, list, pager, filterBar});

  await loadActivity(0);
}

/* 过滤/排序/合并/导出工具条（首屏统计到了才建） */
function renderUserToolbar(d){
  const fb = ust.filterBar;
  if(!fb) return;
  clear(fb);
  const s = d.stats || {};
  const total = d.total || 0;
  const name = (d.items.find(r=>r.uname) || {}).uname || '';
  const top = el('div','flex flex-wrap items-baseline gap-2');
  top.appendChild(el('h1','text-base font-semibold','用户 ' + d.uid));
  if(name) top.appendChild(el('span','text-sm text-muted-foreground',name));
  fb.appendChild(top);

  const stats = el('div','mt-3 flex flex-wrap items-center gap-3 border-t border-border/40 pt-3 tabular-nums sm:gap-5');
  stats.appendChild(statBlock('总互动', fmtN(total)));
  stats.appendChild(statBlock('直播间', fmtN(s.channels || 0)));
  stats.appendChild(statBlock('场次', fmtN(s.sessions || 0)));
  if(s.messages) stats.appendChild(statBlock('弹幕', fmtN(s.messages)));
  stats.appendChild(statBlock('消费', s.spent ? money(s.spent) : '—', true));
  fb.appendChild(stats);

  if(s.first || s.last){
    const times = el('div','mt-2 flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground');
    if(s.first) times.appendChild(el('span', null, '首次 ' + fmtDT(s.first)));
    if(s.last) times.appendChild(el('span', null, '最近 ' + fmtDT(s.last)));
    fb.appendChild(times);
  }

  // 只看：类型筛选
  const chips = el('div','mt-3 flex flex-wrap items-center gap-1 border-t border-border/40 pt-3');
  chips.appendChild(el('span','mr-1 text-[11px] text-muted-foreground','只看：'));
  [0,1,2,3,4,14].forEach(t=>{
    const on = ust.types.includes(t);
    const c = el('button','h-6.5 rounded-full border border-border/60 px-2.5 text-[11px] text-muted-foreground', TYPE_NAME[t]);
    if(on){
      c.style.background = 'color-mix(in oklab, var(--primary) 18%, transparent)';
      c.style.color = 'var(--primary)';
    }
    c.onclick = ()=>{
      const i = ust.types.indexOf(t);
      if(i >= 0) ust.types.splice(i,1);
      else ust.types.push(t);
      ust.page = 0;
      loadActivity(0);
    };
    chips.appendChild(c);
  });
  fb.appendChild(chips);

  // 排序 / 合并开关 / 导出
  const tools = el('div','uact-tools');
  const mkSeg = (label, opts, cur, onPick)=>{
    const wrap = el('div','uact-seg');
    wrap.appendChild(el('span',null, label));
    opts.forEach(([v,t])=>{
      const b = el('button', v === cur ? 'on' : '', t);
      b.onclick = ()=> onPick(v);
      wrap.appendChild(b);
    });
    return wrap;
  };
  tools.appendChild(mkSeg('场次内时间', [['desc','最新在前'],['asc','最早在前']], ust.order, v=>{
    // 只影响同一场次内的先后：本地重排，不重新查询（重查一次要全扫 15~20 秒）
    if(ust.order === v){ return; }
    ust.order = v;
    renderUserToolbar(d);
    drawUserList();
  }));
  const mergeWrap = el('label','uact-seg');
  const mchk = el('input',''); mchk.type = 'checkbox'; mchk.checked = !!ust.mergeSessions;
  mchk.onchange = ()=>{ ust.mergeSessions = mchk.checked; drawUserList(); };
  mergeWrap.append(mchk, el('span', null, '同场次弹幕合并'));
  mergeWrap.title = '按「直播间 + 场次」分组，同场的弹幕/进场/礼物放在一起；关闭后每条记录单独成行';
  tools.appendChild(mergeWrap);

  const expWrap = el('div','uact-seg ml-auto');
  const expSel = document.createElement('select');
  [['csv','CSV'],['jsonl','JSONL'],['txt','纯文本']].forEach(([v,t])=>{
    const o = document.createElement('option'); o.value = v; o.textContent = t; expSel.appendChild(o);
  });
  const expBtn = el('button','expbtn','导出互动记录');
  expBtn.title = '导出这个人的全部互动记录（按当前类型筛选），CSV 可直接用 Excel 打开';
  expBtn.onclick = ()=>{
    const p = new URLSearchParams();
    p.set('fmt', expSel.value);
    if(ust.types.length) p.set('types', ust.types.join(','));
    window.location.href = `/api/user/${ust.uid}/export?${p.toString()}`;
  };
  expWrap.append(expSel, expBtn);
  tools.appendChild(expWrap);
  fb.appendChild(tools);
}

async function loadActivity(page){
  if(ust.loading) return;
  ust.loading = true;
  const pg = Math.max(0, Number(page) || 0);
  const p = new URLSearchParams();
  p.set('offset', pg * ust.pageSize);
  p.set('limit', ust.pageSize);
  if(ust.types.length) p.set('types', ust.types.join(','));
  try{
    const d = await api(`/api/user/${ust.uid}?${p.toString()}`);
    ust.items = d.items || [];
    ust.total = d.total || 0;
    ust.page = pg;
    ust.stats = d.stats || {};
    if(pg === 0) renderUserHead(d);
    renderUserToolbar(d);
    drawUserList();
    renderPager();
  }catch(e){
    clear(ust.list);
    ust.list.appendChild(emptyBox(e.payload && e.payload.needIndex
      ? '跨场次查人需要索引：双击「重建索引.bat」后重试'
      : e.message));
    if(ust.pager) clear(ust.pager);
  }
  ust.loading = false;
}

/* 按场次分组（或平铺）渲染当前页互动记录 */
function drawUserList(){
  const list = ust.list;
  if(!list) return;
  clear(list);
  const items = ust.items || [];
  if(!items.length){
    list.appendChild(emptyBox('这个人还没有任何互动记录'));
    return;
  }
  const asc = ust.order === 'asc';
  const byTs = (a, b)=> asc ? (a.ts - b.ts) : (b.ts - a.ts);
  if(!ust.mergeSessions){
    // 不合并：整页直接按时间排（同样只影响当前页，不重新请求）
    const rows = items.slice().sort(byTs);
    const frag = document.createDocumentFragment();
    rows.forEach(r=> frag.appendChild(actRow(r, false)));
    list.appendChild(frag);
    return;
  }
  const rows = items;
  // 分组：同一场（live_key）放一起
  const groups = new Map();
  rows.forEach(r=>{
    const k = String(r.live_key || r.live_id || '') || ('solo_' + r.ts + '_' + r.uid);
    if(!groups.has(k)) groups.set(k, []);
    groups.get(k).push(r);
  });
  const frag = document.createDocumentFragment();
  groups.forEach((grp)=>{
    grp.sort(byTs);              // 场次内按选择的先后排；场次之间的次序不动
    const first = grp[0];
    const card = el('div','uact-group');
    const hd = el('div','uact-head');
    const who = first.channel_name || first.channel_uid || '';
    const title = first.title || '';
    if(who){
      const nm = a('#/channel/' + first.channel_uid, 'who', who);
      nm.title = '查看主播主页';
      hd.appendChild(nm);
    }
    if(title){
      const t = a(liveHref(first), 'ttl', title);
      t.title = title;
      hd.appendChild(t);
    }
    hd.appendChild(el('span','cnt', grp.length + ' 条'));
    card.appendChild(hd);
    grp.forEach(r=> card.appendChild(actRow(r, true)));
    frag.appendChild(card);
  });
  list.appendChild(frag);
}

function renderPager(){
  const pg = ust.pager;
  if(!pg) return;
  clear(pg);
  pg.className = 'uact-pager';
  const total = ust.total || 0;
  const pages = Math.max(1, Math.ceil(total / ust.pageSize));
  const cur = ust.page + 1;
  const btn = (label, disabled, onClick, title)=>{
    const b = el('button', null, label);
    b.disabled = !!disabled;
    if(!disabled && onClick) b.onclick = onClick;
    if(title) b.title = title;
    return b;
  };
  pg.appendChild(btn('« 首页', cur <= 1, ()=> loadActivity(0)));
  pg.appendChild(btn('‹ 上一页', cur <= 1, ()=> loadActivity(cur - 2)));
  pg.appendChild(el('span', null, `第 ${fmtN(cur)} / ${fmtN(pages)} 页 · 共 ${fmtN(total)} 条`));
  pg.appendChild(btn('下一页 ›', cur >= pages, ()=> loadActivity(cur)));
  pg.appendChild(btn('末页 »', cur >= pages, ()=> loadActivity(pages - 1)));
}

/* ---------- 查人页里的红包统计（用户发过的红包） ---------- */
async function loadUserRedpacket(uid, box){
  const bm = v => '¥' + Number(v || 0).toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
  const tn = (t, name)=> name || (RP_TYPE_NAME[t] ? RP_TYPE_NAME[t] : ('红包(' + t + ')'));
  let d = null;
  try{ d = await api('/api/user/' + uid + '/redpacket'); }catch(e){ return; }
  if(!d || d.error || !d.summary) return;
  const s = d.summary;
  clear(box);
  box.style.display = '';
  const hd = el('div','mb-2.5 flex flex-wrap items-baseline gap-2');
  hd.appendChild(el('span','text-sm font-semibold','红包'));
  hd.appendChild(el('span','text-[11px] text-muted-foreground','这个人发过的红包（录制库）'));
  hd.appendChild(a('#/redpacket','ml-auto text-[11px] text-info hover:underline','全部红包 →'));
  box.appendChild(hd);
  if(!s.count){
    box.appendChild(el('div','py-3 text-center text-xs text-muted-foreground','这个人在已录制的场次里没有发过红包'));
    return;
  }
  const cols = el('div','flex flex-wrap items-center gap-3 tabular-nums sm:gap-5');
  cols.appendChild(statBlock('发送次数', fmtN(s.count || 0)));
  cols.appendChild(statBlock('总金额', bm(s.amount || 0), true));
  cols.appendChild(statBlock('涉及场次', fmtN(s.sessions || 0)));
  cols.appendChild(statBlock('累计人数', fmtN(s.people || 0)));
  box.appendChild(cols);
  const types = s.by_type || [];
  if(types.length){
    const gb = el('div','mt-3 border-t border-border/40 pt-3');
    gb.appendChild(el('div','mb-1.5 text-[11px] text-muted-foreground','按类型'));
    const wrap = el('div','flex flex-wrap gap-1.5');
    types.forEach(t=>{
      const chip = el('div','flex items-center gap-1.5 rounded-lg border border-border/60 bg-background/40 px-2 py-1 text-[11px]');
      chip.appendChild(el('span','', tn(Number(t.type), t.name)));
      chip.appendChild(el('span','text-muted-foreground', fmtN(t.count || 0) + ' 次'));
      chip.appendChild(el('span','font-medium text-amber-600 dark:text-amber-400', bm(t.amount || 0)));
      if(t.people) chip.title = '共 ' + t.people + ' 份（人数）';
      wrap.appendChild(chip);
    });
    gb.appendChild(wrap);
    box.appendChild(gb);
  }
  const rows = d.sessions || [];
  if(rows.length){
    const sb = el('div','mt-3 border-t border-border/40 pt-3');
    sb.appendChild(el('div','mb-1.5 text-[11px] text-muted-foreground','最近发红包的场次'));
    rows.slice(0, 8).forEach(r=>{
      const row = el('div','flex items-center gap-2 rounded-lg px-1 py-1 text-[11px] hover:bg-muted/40');
      const nm = el('span','min-w-0 flex-1 truncate', (r.uname || '(未知主播)') + (r.title ? ' · ' + r.title : ''));
      nm.title = r.title || '';
      row.appendChild(nm);
      row.appendChild(el('span','shrink-0 text-muted-foreground', fmtN(r.count || 0) + ' 次'));
      row.appendChild(el('span','shrink-0 font-medium text-amber-600 dark:text-amber-400', bm(r.amount || 0)));
      sb.appendChild(row);
    });
    box.appendChild(sb);
  }
}

/* ---------- 查人页里的盲盒盈亏 ---------- */
async function loadUserBlind(uid, box){
  const bm = v => '¥' + Number(v || 0).toLocaleString('zh-CN',
    {minimumFractionDigits:2, maximumFractionDigits:2});
  const pnl = v => {
    const sp = el('span','tabular-nums font-semibold', (v > 0 ? '+' : '') + bm(v));
    sp.style.color = v > 0 ? '#e5484d' : (v < 0 ? '#30a46c' : '');
    return sp;
  };
  let d = null;
  try{ d = await api('/api/user/' + uid + '/blind'); }catch(e){ return; }
  if(!d || d.error || !d.summary) return;
  const s = d.summary;
  clear(box);
  box.style.display = '';

  const hd = el('div','mb-2.5 flex flex-wrap items-baseline gap-2');
  hd.appendChild(el('span','text-sm font-semibold','盲盒盈亏'));
  hd.appendChild(el('span','text-[11px] text-muted-foreground','跨全部已录制的直播间'));
  hd.appendChild(a('#/blind','ml-auto text-[11px] text-info hover:underline','全部盲盒 →'));
  box.appendChild(hd);

  if(!s.count){
    box.appendChild(el('div','py-3 text-center text-xs text-muted-foreground','这个人在已录制的场次里没有盲盒开盒记录'));
    return;
  }

  const cols = el('div','flex flex-wrap items-center gap-3 tabular-nums sm:gap-5');
  cols.appendChild(statBlock('开盒次数', fmtN(s.boxes || s.count)));
  cols.appendChild(statBlock('涉及场次', fmtN(s.sessions || 0)));
  cols.appendChild(statBlock('开出价值', bm(s.gift_value)));
  cols.appendChild(statBlock('实付', bm(s.paid_value)));
  const pf = el('div','stat');
  pf.appendChild(el('span','k','净盈亏'));
  pf.appendChild(pnl(s.profit || 0));
  cols.appendChild(pf);
  box.appendChild(cols);
  box.appendChild(el('div','mt-2 text-[11px] text-muted-foreground',
    '盈亏 = 开出价值 − 实付；正值=用户赚（主播亏），负值=用户亏。数据来自录制库，含历史回填。'));

  const gifts = d.gifts || [];
  if(gifts.length){
    const gb = el('div','mt-3 border-t border-border/40 pt-3');
    gb.appendChild(el('div','mb-1.5 text-[11px] text-muted-foreground','开出的礼物'));
    const wrap = el('div','flex flex-wrap gap-1.5');
    gifts.forEach(g=>{
      const chip = el('div','flex items-center gap-1.5 rounded-lg border border-border/60 bg-background/40 px-2 py-1 text-[11px]');
      chip.appendChild(el('span','max-w-[10rem] truncate', g.name + ' ×' + fmtN(g.num)));
      chip.appendChild(pnl(g.profit));
      chip.title = '开出 ' + bm(g.gift_value) + ' · 实付 ' + bm(g.paid_value);
      wrap.appendChild(chip);
    });
    gb.appendChild(wrap);
    box.appendChild(gb);
  }

  const rows = d.sessions || [];
  if(rows.length){
    const sb = el('div','mt-3 border-t border-border/40 pt-3');
    sb.appendChild(el('div','mb-1.5 text-[11px] text-muted-foreground','最近开盒的场次'));
    const tbl = el('div','flex flex-col gap-1');
    rows.slice(0, 8).forEach(r=>{
      const row = el('div','flex items-center gap-2 rounded-lg px-1 py-1 text-[11px] hover:bg-muted/40');
      const nm = r.channel
        ? a('#/channel/' + r.channel, 'w-40 shrink-0 truncate text-info hover:underline', r.uname || ('uid ' + r.channel))
        : el('span','w-40 shrink-0 truncate', r.uname || '(未知)');
      nm.title = r.uname || '';
      row.appendChild(nm);
      row.appendChild(el('span','min-w-0 flex-1 truncate text-muted-foreground', r.title || ''));
      row.appendChild(el('span','shrink-0 text-muted-foreground', fmtN(r.count) + ' 次'));
      row.appendChild(el('span','w-24 shrink-0 text-right text-muted-foreground', '开出 ' + bm(r.gift_value)));
      row.appendChild(pnl(r.profit));
      tbl.appendChild(row);
    });
    sb.appendChild(tbl);
    box.appendChild(sb);
  }
}

function renderUserHead(d){
  const h = ust.head;
  if(h){ clear(h); const s = d.stats || {}; const nm=(d.items.find(r=>r.uname)||{}).uname||'';
    h.appendChild(el('div','text-sm font-semibold','用户 ' + d.uid + (nm ? ' · ' + nm : '')));
    h.appendChild(el('div','mt-1 text-[11px] text-muted-foreground', `总互动 ${fmtN(d.total)} 条`));
  }
  // 互动次数前十的主播（随类型筛选联动）
  const tb = ust.topBox;
  if(tb){
    clear(tb);
    const tc = d.top_channels || [];
    tb.style.display = tc.length ? '' : 'none';
    if(tc.length){
      const head1 = el('div','mb-2.5 flex items-baseline gap-2');
      head1.appendChild(el('span','text-xs font-semibold','互动最多的主播'));
      head1.appendChild(el('span','text-[10px] text-muted-foreground','Top 10 · 按当前筛选统计'));
      tb.appendChild(head1);
      const max = Math.max(tc[0].cnt || 1, 1);
      const rows = el('div','flex flex-col gap-1.5');
      tc.forEach((c, i)=>{
        const row = el('div','flex items-center gap-2 text-[12px]');
        row.appendChild(el('span','w-5 shrink-0 text-right tabular-nums text-muted-foreground', String(i+1)));
        const nm = a('#/channel/' + c.channel, 'w-36 shrink-0 truncate text-info hover:underline', c.channel_name || ('uid ' + c.channel));
        nm.title = c.channel_name || ('uid ' + c.channel);
        row.appendChild(nm);
        const track = el('div','h-2 min-w-0 flex-1 overflow-hidden rounded-full bg-muted');
        const fill = el('div','h-full rounded-full bg-primary');
        fill.style.width = Math.max(3, Math.round((c.cnt || 0) / max * 100)) + '%';
        track.appendChild(fill);
        row.appendChild(track);
        const num = el('span','w-24 shrink-0 text-right tabular-nums text-muted-foreground',
          fmtN(c.cnt) + ' 条' + (c.paid ? ' · ' + money(c.paid) : ''));
        num.title = c.paid ? ('该直播间消费 ' + money(c.paid)) : '互动 ' + fmtN(c.cnt) + ' 次';
        row.appendChild(num);
        rows.appendChild(row);
      });
      tb.appendChild(rows);
    }
  }
}

/* 新的互动记录行：时间 + 发言人：内容（进场显示「进入了直播间」，礼物带金额） */
function actRow(r, inGroup){
  const card = el('div', inGroup ? 'uact-row' : 'uact-card' + (r.type === 4 ? ' enter' : ''));
  if(r.type === 4) card.classList.add('enter');
  const line = inGroup ? card : el('div','line');
  if(!inGroup) card.appendChild(line);
  if(!inGroup){
    const tp = el('span','tp', TYPE_NAME[r.type] || String(r.type));
    tp.style.color = TYPE_COLOR[r.type] || 'var(--muted-foreground)';
    line.appendChild(tp);
  }
  line.appendChild(el('span','t', r.ts ? fmtDT(r.ts) : ''));
  const unameTxt = r.uname || (r.uid ? String(r.uid) : '') || '匿名';
  const sep = r.type === 4 ? ' ' : '：';
  const who = r.uid
    ? a('#/user/' + r.uid, 'who', unameTxt + sep)
    : el('span','who', unameTxt + sep);
  who.title = 'uid ' + (r.uid || '');
  line.appendChild(who);
  if(r.type === 4){
    line.appendChild(el('span','msg','进入了直播间'));
  }else{
    const m = el('span','msg');
    fillMessage(m, r);
    line.appendChild(m);
    if(r.type === 14 && r.extra && typeof r.extra === 'object' && r.extra.rp_cond){
      const cd = el('span','shrink-0 rounded px-1.5 py-0.5 text-[10px] bg-rose-500/10 text-rose-600 dark:text-rose-400');
      cd.textContent = '条件：' + r.extra.rp_cond;
      cd.title = '红包信息：' + JSON.stringify(r.extra);
      line.appendChild(cd);
    }
    const pc = priceCell(r, 'price');
    if(pc.textContent) line.appendChild(pc);
  }
  return card;
}

/* ---------- 录制端（recorder） ---------- */
let REC_TIMER = null, REC_REFS = null, REC_LISTS = {}, REC_WATCH_TICK = 0, DISC_TICK = null;
let REC_FILTER = {sources: new Set()};   // 「正在录制」按名单/来源筛（可多选；空=全部）
let REC_LIST_META = {labels:{}, active:[], accounts:[], intervals:{}};
const REC_VIEW = viewPref('recorder', {cover:false, cols:'single'});
let REC_LIST_SIG = '', REC_TIMER_LISTS = null;

/* 名单 = 文件名即名字（lists/<名单名>.txt），一个名单只有一个名字。
   这里提供前端通用的合法性/默认名/排序/配色 helper。 */
function isCustomListKind(k){ return isListKind(k); }   // 兼容旧调用：非保留字即自定义名单
function isListKind(k){
  const s = String(k || '').trim();
  if(!s || s.length > 40 || s === '.' || s === '..') return false;
  if(['watch','discover','follow'].includes(s.toLowerCase()) || s.startsWith('follow:')) return false;
  if(/[\\/:*?"<>|\r\n\t]/.test(s) || s.endsWith('.txt')) return false;
  return true;
}
function defaultListLabel(k){ return String(k || ''); }   // 名单名即显示名
function listKindSort(a, b){ return String(a).localeCompare(String(b), 'zh'); }
// 名单按名字稳定配色：同名同色，撞色时按名单顺序顺延（见 assignListColors）
const LIST_COLORS = ['indigo','sky','fuchsia','orange','rose','cyan','emerald','violet'];
// 固定来源占用 emerald（关注）/ violet（寻播）/ amber（监控）；
// 自定义名单分配时跳过这两个固定色，避免与进度条冲突。
const RESERVED_SOURCE_COLORS = new Set(['emerald','violet']);
let LIST_COLOR_MAP = {};
function _listHash(s){
  let h = 0;
  for(let i = 0; i < s.length; i++){ h = (h * 31 + s.charCodeAt(i)) >>> 0; }
  return h;
}
/** 给已建名单稳定分配互不相同的颜色（同名同色；哈希撞色时顺序顺延）。 */
function assignListColors(kinds){
  const used = new Set();
  LIST_COLOR_MAP = {};
  (kinds || []).slice().sort(listKindSort).forEach(k=>{
    const key = String(k || '');
    let pool = LIST_COLORS.filter(c=>!RESERVED_SOURCE_COLORS.has(c) && !used.has(c));
    if(!pool.length) pool = LIST_COLORS.filter(c=>!used.has(c));
    if(!pool.length) return;
    const c = pool[_listHash(key) % pool.length];
    LIST_COLOR_MAP[key] = c;
    used.add(c);
  });
  return LIST_COLOR_MAP;
}
function listColor(k){
  const key = String(k || '');
  return LIST_COLOR_MAP[key] || LIST_COLORS[_listHash(key) % LIST_COLORS.length];
}
function sourceColor(k){
  const key = String(k || '');
  if(key === 'watch') return 'amber';
  if(key === 'follow') return 'emerald';
  if(key === 'discover') return 'violet';
  return listColor(key);
}
// 站点主题的实际色值（与 site.css 里的 *-500/10 一致）。
// 注意：编译后的 CSS 缺 bg-orange-500 / bg-cyan-500 等纯色类，
// 名额条/图例一律用内联颜色，避免某些名单「分配到了颜色却看不到」。
const SOURCE_HEX = {
  indigo:'#625fff', sky:'#00a5ef', fuchsia:'#e12afb', orange:'#fe6e00',
  rose:'#ff2357', cyan:'#00b7d7', emerald:'#00bb7f', violet:'#8d54ff',
  amber:'#f99c00',
};
function sourceHex(k){ return SOURCE_HEX[sourceColor(k)] || '#94a3b8'; }
function listSoftClass(k){
  const c = sourceColor(k);
  return 'bg-' + c + '-500/10 text-' + c + '-600 dark:text-' + c + '-400';
}

function clearRecTimer(){
  if(REC_TIMER){ clearInterval(REC_TIMER); REC_TIMER = null; }
  if(REC_TIMER_LISTS){ clearInterval(REC_TIMER_LISTS); REC_TIMER_LISTS = null; }
  if(DISC_TICK){ clearInterval(DISC_TICK); DISC_TICK = null; }
  // 不能清 REC_REFS：录制页视图会保活（DOM 被缓存而不是销毁），
  // 切走时清掉它会让切回来 / 点击视图切换按钮后的 loadRecorder 全部直接 return，
  // 表现成「点了有封面/无封面/单列/多列没反应，必须刷新一次」。
}

/* 寻播倒计时：后端每 5 秒给一次 next_in，这里用本地 deadline 每秒递减，避免数字一跳一跳。 */
function startDiscTick(){
  if(DISC_TICK) return;
  DISC_TICK = setInterval(()=>{
    document.querySelectorAll('[data-disc-dl]').forEach(x=>{
      const dl = Number(x.dataset.discDl) || 0;
      const left = Math.max(0, Math.round((dl - Date.now()) / 1000));
      x.textContent = String(left);
    });
  }, 1000);
}

const REC_TYPE = {0:'弹幕',1:'礼物',2:'舰长',3:'醒目留言',4:'进场',14:'红包'};

async function pageRecorder(){
  clear(app);
  // 记录本次渲染的名单签名，避免定时器重复触发重渲染
  REC_LISTS = {};
  REC_LIST_META = {labels:{}, active:[], accounts:[], intervals:{}};

  const bar = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  const top = el('div','flex flex-wrap items-center justify-between gap-3');
  const left = el('div','flex items-center gap-2');
  const dot = el('span','size-2.5 rounded-full');
  const stateText = el('span','text-sm font-semibold');
  const sub = el('span','text-[11px] text-muted-foreground');
  left.append(dot, stateText, sub);
  const btns = el('div','flex items-center gap-2');
  const btnStart = el('button','h-8 rounded-lg bg-primary px-4 text-xs font-semibold text-primary-foreground hover:opacity-90','启动录制');
  const btnStop = el('button','h-8 rounded-lg border border-border/60 px-4 text-xs font-semibold text-muted-foreground hover:bg-muted','停止录制');
  btns.append(btnStart, btnStop);
  top.append(left, btns);
  bar.appendChild(top);

  const stats = el('div','mt-3 flex flex-wrap items-center gap-3 border-t border-border/40 pt-3 tabular-nums sm:gap-5');
  bar.appendChild(stats);
  const hint = el('div','mt-2 text-[11px] text-muted-foreground',
    '「启动录制」拉起的是连接层 worker，规则层 controller 由它自动带起（约 10 秒）；'
    + '数据来自 recorder/data/danmakus_local.sqlite3');
  bar.appendChild(hint);
  app.appendChild(bar);

  // ---- 名单卡（按是否有目标决定显示；名称来自 /api/lists 的 list_labels 自定义名）
  // 先把名单标签与活跃名单拿回来：没有目标的名单卡片不显示；有目标的显示。
  let cfgRec = {};
  try{ cfgRec = await api('/api/config'); }catch(e){}
  let LIST_META = {labels:{}, active:[], intervals:{}};
  try{
    const lm = await api('/api/lists');
    LIST_META = {
      labels: lm.list_labels || {},
      active: lm.active_kinds || [],
      accounts: lm.accounts || [],
      intervals: lm.intervals || {},
      watch_targets: lm.watch_targets,
      has_targets: lm.list_has_targets || {},
    };
  }catch(e){}
  // 名单配色先分配好：gs/vr 这类哈希撞色的名单会顺延到不同颜色
  assignListColors(LIST_META.active || []);
  REC_LIST_META = LIST_META;
  REC_LIST_SIG = JSON.stringify([LIST_META.active || [], LIST_META.labels || {},
                                 LIST_META.watch_targets || 0, LIST_META.accounts || []]);
  const _hasTargets = (kind)=>{
    // watch 卡恒显示：即使名单为空也要露出「添加监控」入口
    if(kind === 'watch') return true;
    return (LIST_META.active || []).includes(kind);
  };
  const _label = (kind, dflt)=> (LIST_META.labels && LIST_META.labels[kind]) || dflt || defaultListLabel(kind);
  REC_LISTS = {};
  const listCards = [];
  const _listSpecs = [
    {kind:'watch', cls:'bg-amber-500/15 text-amber-600 dark:text-amber-400', expand:true,
     hint:'未开播也监控 · 优先级最高', placeholder:'主播 UID / 房间号', addText:'添加监控',
     tip:'名单长期保留，主播没开播也保持连接监听；不要求关注。开播后自动切到正式录制场次。'},
  ];
  // 已建名单按后端 active_kinds 动态生成卡片规格（名单名即文件名，无内置特例）
  (LIST_META.active || []).slice().sort(listKindSort).forEach(kind=>{
    _listSpecs.push({
      kind, cls: listSoftClass(kind),
      hint: '自由排序名单 · 在优先级面板调顺序',
      placeholder: '主播 UID / 房间号',
      addText: '加入',
      tip: '可在「录制优先级」面板里自由排序、改名；每 60 秒批量查一次开播状态。'
          + '名单文件在 recorder/lists/' + kind + '.txt（一行一个 uid）。',
    });
  });
  _listSpecs.forEach(spec=>{
    // 没有目标的名单不显示（watch 恒显示）；显示名/徽标来自自定义名称
    if(!_hasTargets(spec.kind)) return;
    const nm = _label(spec.kind, spec.kind === 'watch' ? '24 小时常驻监控' : defaultListLabel(spec.kind));
    const full = Object.assign({}, spec, {
      title: nm, badge: (spec.kind === 'watch' ? '监控' : nm), badgeClass: spec.cls,
      addText: spec.kind === 'watch' ? '添加监控' : ('加入' + nm),
    });
    const c = mkListCard(full);
    app.appendChild(c.el);
    listCards.push(c.el);
    REC_LISTS[spec.kind] = c.refs;
  });

  // ---- 录制优先级（高 → 低）：watch 固定最前 / discover 固定最后，中间可自由排序/改名 ----
  // 默认展开，直接放在名单卡片之后；↑↓ 立即生效（不点保存，无需去设置页）
  try{
    const wrap = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
    const head = el('div','mb-2 flex flex-wrap items-center gap-2');
    head.appendChild(el('span','text-xs font-semibold','录制优先级（高 → 低）'));
    const hint = el('span','text-[10px] text-muted-foreground',
      '24 小时监控固定最前、自动寻播固定最后；中间项用 ↑ ↓ 调顺序，改完立刻生效');
    head.appendChild(hint);
    wrap.appendChild(head);
    const pool = el('div','flex flex-col gap-1.5');
    wrap.appendChild(pool);
    const curCfg = Object.assign({}, cfgRec || {});
    const labelOf2 = (t)=>{
      if(isListKind(t)) return defaultListLabel(t);   // 名单名即显示名
      if(t === 'follow') return '关注';
      if(String(t).startsWith('follow:')){
        const u = String(t).slice(7);
        const a = (curCfg.accounts || []).find(x=>String(x.uid || x.id) === u);
        return (a && a.name && a.name !== u) ? (a.name + '(' + u + ')') : u;
      }
      return t;
    };
    const hasT2 = Object.assign({}, curCfg.list_has_targets || {});
    const acctOf2 = (u)=> (curCfg.accounts || []).find(x=>String(x.uid || x.id) === String(u));
    const acctFollowOk2 = (a)=> !!a && a.enabled !== false && a.cookie_set !== false && a.follow_enabled !== false;
    let ord2 = (Array.isArray(curCfg.priority_order) ? curCfg.priority_order.slice() : [])
      .filter(t => (t.startsWith('follow:') || t === 'follow' || hasT2[t] === true))
      .filter(t => {
        if(!String(t).startsWith('follow:')) return true;
        const a = acctOf2(String(t).slice(7));
        return !a || acctFollowOk2(a);
      });
    (curCfg.accounts || []).forEach(a=>{
      if(!acctFollowOk2(a)) return;
      const t = 'follow:' + (a.uid || a.id);
      if(!ord2.includes(t)) ord2.push(t);
    });
    Object.keys(hasT2).filter(t=>hasT2[t]).sort(listKindSort).forEach(t=>{ if(!ord2.includes(t)) ord2.push(t); });
    const uniq2 = []; ord2.forEach(t=>{ if(!uniq2.includes(t)) uniq2.push(t); }); ord2 = uniq2;
    const saveOrder = async ()=>{
      try{ await postJSON('/api/config', {priority_order: ord2.slice()}); }catch(e){}
    };
    const paint2 = ()=>{
      clear(pool);
      const top = el('div','flex items-center gap-2 rounded-md border border-border/70 bg-amber-500/10 px-2 py-1.5 text-[12px]');
      top.appendChild(el('span','font-semibold','24 小时监控'));
      top.appendChild(el('span','text-[11px] text-muted-foreground','固定最高'));
      pool.appendChild(top);
      ord2.forEach((t, idx)=>{
        const row = el('div','flex items-center gap-2 rounded-md border border-border/70 bg-background/60 px-2 py-1.5 text-[12px]');
        row.appendChild(el('span','w-5 text-center text-[11px] text-muted-foreground', String(idx + 1)));
        row.appendChild(el('span','font-medium', labelOf2(t)));
        const up = el('button','ml-auto rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-muted','↑');
        const dn = el('button','rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-muted','↓');
        up.type = 'button'; dn.type = 'button';
        up.disabled = idx === 0; dn.disabled = idx === ord2.length - 1;
        if(up.disabled) up.className += ' opacity-30';
        if(dn.disabled) dn.className += ' opacity-30';
        up.onclick = ()=>{ if(idx > 0){ [ord2[idx-1], ord2[idx]] = [ord2[idx], ord2[idx-1]]; paint2(); saveOrder(); } };
        dn.onclick = ()=>{ if(idx < ord2.length - 1){ [ord2[idx+1], ord2[idx]] = [ord2[idx], ord2[idx+1]]; paint2(); saveOrder(); } };
        row.append(up, dn);
        pool.appendChild(row);
      });
      const bot = el('div','flex items-center gap-2 rounded-md border border-border/70 bg-violet-500/10 px-2 py-1.5 text-[12px]');
      bot.appendChild(el('span','font-semibold','自动寻播'));
      bot.appendChild(el('span','text-[11px] text-muted-foreground','固定最低'));
      pool.appendChild(bot);
    };
    paint2();
    // 名单改名（名字即文件名，调用 /api/list/rename 重命名文件，保存即生效）
    const rnWrap = el('div','mt-2 flex flex-wrap items-center gap-2');
    Object.keys(hasT2).filter(k=>hasT2[k] && isListKind(k)).sort(listKindSort).forEach(k=>{
      const cell = el('div','flex items-center gap-1.5');
      cell.appendChild(el('span','text-[11px] text-muted-foreground', '改名'));
      const inp = el('input','h-7 w-32 rounded-md border border-border/70 bg-background/70 px-2 text-[12px] outline-none');
      inp.value = k; inp.placeholder = k; inp.maxLength = 40;
      inp.title = '重命名名单「' + k + '」（文件 recorder/lists/' + k + '.txt 同步改名）';
      inp.onchange = async ()=>{
        const nv = inp.value.trim();
        if(!nv || nv === k){ inp.value = k; return; }
        try{
          const r = await postJSON('/api/list/rename', {kind: k, name: nv});
          if(r && r.ok){ setTimeout(()=>{ try{ pageRecorder(); }catch(e){} }, 300); }
          else { inp.value = k; alert('改名失败：' + ((r && r.error) || '未知')); }
        }catch(e){ inp.value = k; alert('改名失败：' + e.message); }
      };
      cell.appendChild(inp);
      rnWrap.appendChild(cell);
    });
    if(rnWrap.children.length){ wrap.appendChild(rnWrap); }
    app.appendChild(wrap);
  }catch(e){}

  const roomBox = el('div','mb-3');
  app.appendChild(roomBox);
  const feedBox = el('div','');
  app.appendChild(feedBox);

  // 增加名单按钮（在已显示的名单卡片之后、房间列表之前；没有 cards 时也显示）
  try{
    const addWrap = el('div','mb-3 flex flex-wrap items-center gap-2');
    const addListBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-semibold text-muted-foreground hover:bg-muted','＋ 增加名单');
    addListBtn.type = 'button';
    // 名单名 = 文件名（数量不限）；新建时直接输入名字
    addListBtn.title = '新建一个名单：输入名字，直接生成 recorder/lists/<名字>.txt';
    const addHint = el('span','text-[11px] text-muted-foreground', '名字即文件名，可随时改名、排序');
    addListBtn.onclick = async ()=>{
      if(addListBtn.dataset.busy) return;
      const nv = window.prompt('新名单的名字？（将生成 recorder/lists/<名字>.txt，一行一个 uid）', '');
      if(nv === null) return;
      const name = nv.trim();
      if(!name){ addHint.textContent = '名字不能为空'; return; }
      addListBtn.dataset.busy = '1'; addListBtn.disabled = true; addListBtn.textContent = '创建中…';
      try{
        const r = await postJSON('/api/list/create', {name});
        if(r && r.ok){ addHint.textContent = '✓ 已创建 ' + (r.name || r.kind); setTimeout(()=>pageRecorder(), 600); }
        else { addHint.textContent = '创建失败：' + ((r && r.error) || '未知'); addListBtn.disabled = false; }
      }catch(e){ addHint.textContent = '创建失败：' + e.message; addListBtn.disabled = false; }
      addListBtn.dataset.busy = '';
    };
    addWrap.append(addListBtn, addHint);
    if(listCards.length) app.insertBefore(addWrap, listCards[listCards.length - 1].nextSibling || roomBox);
    else app.insertBefore(addWrap, roomBox);
  }catch(e){}

  const refs = {dot, stateText, sub, stats, roomBox, feedBox, btnStart, btnStop,
                slotBox: el('div','mb-3'), discBox: el('div','mb-3')};
  app.insertBefore(refs.discBox, roomBox);
  // 名额是「现在还能不能录」的总览，放在三张名单前面先看到
  if(listCards.length) app.insertBefore(refs.slotBox, listCards[0]);
  else app.insertBefore(refs.slotBox, refs.discBox);
  startDiscTick();
  REC_REFS = refs;

  btnStart.onclick = async ()=>{
    btnStart.disabled = true; btnStart.textContent = '启动中…';
    try{ await api('/api/recorder/start', {method:'POST', body:'{}'}); }catch(e){}
    btnStart.disabled = false; btnStart.textContent = '启动录制';
    setTimeout(loadRecorder, 700);
  };
  btnStop.onclick = async ()=>{
    btnStop.disabled = true; btnStop.textContent = '停止中…';
    try{ await api('/api/recorder/stop', {method:'POST', body:'{}'}); }catch(e){}
    btnStop.disabled = false; btnStop.textContent = '停止录制';
    setTimeout(loadRecorder, 700);
  };

  REC_WATCH_TICK = 0;
  await loadRecorder();
  await loadLists();
  startRecPolls();
}

/* 录制页轮询：首次进入时启动；视图保活命中缓存时也会重新调用（切走时轮询已被停掉） */
function startRecPolls(){
  startDiscTick();
  if(REC_TIMER) return;
  REC_TIMER = setInterval(loadRecorder, 5000);
  // 名单增删/改名后，重新渲染本页（空名单隐藏、新名单出现）
  REC_TIMER_LISTS = setInterval(async ()=>{
    if(!REC_REFS || !document.body.contains(REC_REFS.stateText)){ clearInterval(REC_TIMER_LISTS); return; }
    try{
      const lm = await api('/api/lists');
      const sig = JSON.stringify([lm.active_kinds || [], lm.list_labels || {},
                                  lm.watch_targets || 0, lm.accounts || []]);
      if(sig !== (REC_LIST_SIG || '')){ REC_LIST_SIG = sig; pageRecorder(); }
    }catch(e){}
  }, 12000);
}

/* 寻播进度：四类来源各一小块 —— 倒计时 + 上次抓到的房间。
   数据来自 controller_state.json 的 disc_sched（controller 每轮写一次），
   这里只负责画，不改任何状态。 */
function drawDiscover(box, d){
  if(!box) return;
  clear(box);
  const dc = d.discover || {};
  const srcs = dc.sources || [];
  const card = el('div','rounded-xl border border-border/60 bg-card/40 p-4');
  const head = el('div','mb-2 flex flex-wrap items-center gap-2');
  head.appendChild(el('span','text-xs font-semibold','主动寻播'));
  if(!dc.on){
    head.appendChild(el('span','rounded bg-muted px-1.5 py-0.5 text-[10px] font-semibold text-muted-foreground','已关闭'));
  }else if(!dc.controller){
    head.appendChild(el('span','rounded bg-destructive/15 px-1.5 py-0.5 text-[10px] font-semibold text-destructive','规则层未运行'));
  }else{
    head.appendChild(el('span','rounded bg-violet-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-violet-600 dark:text-violet-400','运行中'));
  }
  head.appendChild(el('span','text-[10px] text-muted-foreground',
    `空位 ${fmtN(dc.slots || 0)} / 目标 ${fmtN(dc.target || 0)}`
    + (dc.alive ? ` · 确认在播 ${fmtN(dc.alive)}` : '')));
  card.appendChild(head);

  if(!srcs.length){
    card.appendChild(el('div','text-[11px] text-muted-foreground',
      dc.on ? '规则层还没写出调度状态（等下一轮；或检查 controller 是否在跑）'
            : '寻播已关闭（「参数设置」里打开「主动寻播」）'));
    box.appendChild(card);
    return;
  }

  const r = REC_REFS || {};
  r.discDL = r.discDL || {}; r.discLastIn = r.discLastIn || {};
  const grid = el('div','grid gap-2 sm:grid-cols-2 xl:grid-cols-4');

  srcs.forEach(s=>{
    const b = el('div','rounded-lg border border-border/50 bg-background/40 p-2.5');
    const top = el('div','mb-1 flex items-center justify-between gap-2');
    top.appendChild(el('span','text-[11px] font-semibold', s.label || s.key));
    top.appendChild(el('span','text-[10px] tabular-nums text-muted-foreground',
      s.items_n ? (s.items_n + ' 个条目') : '未配置'));
    b.appendChild(top);

    // 倒计时：后端每 5 秒给一次 next_in，这里换算成本地 deadline，再由 1 秒 ticker 递减
    const line = el('div','text-[11px] leading-relaxed text-muted-foreground');
    if(s.next_item){
      // 每轮只跑一个来源，其余到期来源 next_in 会一直是 0 —— 那不是「立刻就跑」，
      // 是「排队等上一个跑完」，直接显示 0 秒会让人以为卡住了。
      if((s.next_in || 0) < 1){
        line.append('排队中 · ', s.next_item);
      }else{
        const prev = r.discLastIn[s.key];
        let dl = r.discDL[s.key];
        if(dl == null || s.next_in > (prev == null ? -1 : prev) + 1.5){
          dl = Date.now() + Math.round((s.next_in || 0) * 1000);
          r.discDL[s.key] = dl;
        }
        r.discLastIn[s.key] = s.next_in || 0;
        const num = el('span','font-semibold tabular-nums text-foreground','--');
        num.dataset.discDl = String(dl);
        num.textContent = String(Math.max(0, Math.round((dl - Date.now()) / 1000)));
        line.append('倒计时 ', num, ' 秒后 ', s.next_item);
      }
    }else{
      line.textContent = '暂不运行（没有可用条目）';
    }
    b.appendChild(line);

    // 上一轮结果
    const last = s.last || {};
    if(last.at){
      const res = el('div','mt-1 text-[11px] leading-relaxed');
      if(last.ok){
        res.appendChild(el('span','text-emerald-600 dark:text-emerald-400','成功'));
        res.appendChild(el('span','text-muted-foreground',
          '：本次获取到 ' + fmtN(last.cands || 0) + ' 个房间号'
          + (last.started ? ('，加入录制 ' + last.started + ' 个') : '，本轮没有新开')));
      }else{
        res.appendChild(el('span','text-destructive','失败'));
        res.appendChild(el('span','text-muted-foreground','：' + (last.error || '未知错误')));
      }
      b.appendChild(res);

      (last.rooms || []).forEach(rm=>{
        const one = el('div','mt-1 rounded border border-border/40 bg-card/60 px-1.5 py-1 text-[10px] leading-relaxed');
        one.appendChild(el('div','text-foreground',
          '主播：' + (rm.uname || rm.uid || '-') + '　标题：' + (rm.title || '(无)')));
        one.appendChild(el('div','text-muted-foreground',
          '分区：' + (rm.area || '未知') + '　· 已加入录制'));
        b.appendChild(one);
      });
      if(last.item)
        b.appendChild(el('div','mt-1 text-[10px] text-muted-foreground/70',
          '上轮：' + last.item + ' · ' + fmtTime(last.at * 1000)));
    }
    grid.appendChild(b);
  });

  card.appendChild(grid);
  box.appendChild(card);
}

/* 名单卡片（24h 监控 / 优先录制 / 补位共用）：
   三张卡长得一样，只有文案、徽标颜色和接口参数不同。 */
function mkListCard(spec){
  const {kind, title, badge, badgeClass, hint, placeholder, addText, tip, expand} = spec;
  // 折叠记忆（localStorage，按 kind+名字）：默认收起；watch 卡默认展开露出加人入口
  const ckKey = 'dmlist_open_' + kind;
  let opened = !!expand;
  try{
    const v = localStorage.getItem(ckKey);
    if(v !== null) opened = v === '1';
  }catch(e){}
  const card = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  const head = el('div','mb-0 flex w-full cursor-pointer flex-wrap items-center gap-2 text-left');
  const foldArrow = el('span','w-3 shrink-0 text-[11px] text-muted-foreground','▸');
  head.appendChild(foldArrow);
  head.appendChild(el('span','text-xs font-semibold', title));
  // 不再重复放「徽标」（徽标与标题是同一个名字，会出现黑名+蓝名两个）
  const count = el('span','rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground');
  const liveN = el('span','rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground');
  head.append(count, liveN);
  head.appendChild(el('span','text-[10px] text-muted-foreground', hint));
  // 监控卡在收起态也保留一个明显的加人入口（点一下展开并聚焦输入框）
  if(kind === 'watch'){
    const qa = el('button','ml-auto rounded border border-primary/40 px-2 py-0.5 text-[10px] text-primary hover:bg-primary/10','+ ' + addText);
    qa.type = 'button';
    qa.title = '展开卡片，输入主播 UID 或房间号添加 24 小时监控';
    qa.onclick = (ev)=>{
      ev.stopPropagation();
      setOpen(true);
      setTimeout(()=>{ try{ input.focus(); }catch(e){} }, 0);
    };
    head.appendChild(qa);
  }
  // 名单改名（在名单卡里直接改）：名字即文件名，调用 /api/list/rename 重命名文件
  if(isListKind(kind)){
    const rnBtn = el('button','rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-muted','改名');
    rnBtn.type = 'button';
    rnBtn.title = '重命名这个名单（文件 recorder/lists/' + kind + '.txt 同步改名）';
    rnBtn.onclick = ()=>{
      const nv = window.prompt('给这个名单改个名字？', kind);
      if(nv === null) return;
      const clean = nv.trim().slice(0, 40);
      if(!clean || clean === kind) return;
      postJSON('/api/list/rename', {kind: kind, name: clean}).then(r=>{
        if(r && r.ok){ setTimeout(()=>pageRecorder(), 400); }
        else { alert('改名失败：' + ((r && r.error) || '未知')); }
      }).catch(e=>alert('改名失败：' + e.message));
    };
    rnBtn.onclick = ((orig)=>(ev)=>{ ev.stopPropagation(); orig(); })(rnBtn.onclick);
    head.appendChild(rnBtn);
  }
  // 自定义名单显示「删除名单」按钮：删除文件并移除
  if(isListKind(kind)){
    const delBtn = el('button','ml-auto rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive','删除名单');
    delBtn.type = 'button';
    delBtn.title = '删除这个名单（清空目标），下一轮生效';
    delBtn.onclick = async ()=>{
      if(delBtn.dataset.busy) return;
      delBtn.dataset.busy = '1'; delBtn.disabled = true; delBtn.textContent = '删除中…';
      try{
        const r = await postJSON('/api/list/delete', {kind});
        if(r && r.ok){ setTimeout(()=>pageRecorder(), 500); }
        else { delBtn.textContent = '删除失败'; delBtn.disabled = false; }
      }catch(e){ delBtn.textContent = '删除失败'; delBtn.disabled = false; }
      delBtn.dataset.busy = '';
    };
    delBtn.onclick = ((orig)=>(ev)=>{ ev.stopPropagation(); orig(); })(delBtn.onclick);
    head.appendChild(delBtn);
  }
  card.appendChild(head);

  // 折叠时只有一行标题；展开才显示输入框/目标列表/提示（默认收起）
  const foldBody = el('div','mt-3');
  card.appendChild(foldBody);
  const setOpen = (v)=>{
    opened = v;
    foldBody.classList.toggle('hidden', !v);
    foldArrow.textContent = v ? '▾' : '▸';
    head.setAttribute('aria-expanded', v ? 'true' : 'false');
    try{ localStorage.setItem(ckKey, v ? '1' : '0'); }catch(e){}
  };
  head.onclick = ()=> setOpen(!opened);
  setOpen(opened);

  const form = el('div','relative flex flex-wrap items-center gap-2');
  const input = el('input','h-8 w-56 rounded-lg border border-border/70 bg-background/70 px-2.5 text-xs outline-none placeholder:text-muted-foreground');
  input.placeholder = placeholder;
  // 搜索联想面板（输入主播名/UID 弹候选；点候选直接加入名单）
  const sug = el('div','absolute left-0 top-full z-30 mt-1 hidden w-72 max-h-64 overflow-auto rounded-lg border border-border/70 bg-background shadow-lg');
  const typeSel = el('select','h-8 rounded-lg border border-border/70 bg-background/70 px-2 text-xs outline-none');
  [['uid','主播 UID'],['room','房间号']].forEach(([v,t])=>{
    const o = el('option',null,t); o.value = v; typeSel.appendChild(o);
  });
  const add = el('button','h-8 rounded-lg bg-primary px-3 text-xs font-semibold text-primary-foreground hover:opacity-90', addText);
  form.append(input, typeSel, add);
  form.appendChild(sug);
  foldBody.appendChild(form);

  const tipEl = el('div','mt-1.5 text-[11px] text-muted-foreground', tip);
  foldBody.appendChild(tipEl);
  const list = el('div','mt-2 flex flex-col gap-1.5');
  foldBody.appendChild(list);

  const refs = {kind, title, list, count, live: liveN, tip: tipEl, input, typeSel, add, addText};
  // ---- 搜索联想：与首页「搜索主播」同一接口 /api/channels?q=
  let sugTimer = null, sugSeq = 0;
  const hideSug = ()=>{ sug.classList.add('hidden'); clear(sug); };
  const drawSug = (items, kw)=>{
    clear(sug);
    if(!kw){ sug.classList.add('hidden'); return; }
    if(!items.length){
      sug.appendChild(el('div','px-2 py-2 text-[11px] text-muted-foreground','没有匹配的主播，可直接输入纯数字 UID/房间号后点「加入」'));
      sug.classList.remove('hidden');
      return;
    }
    items.forEach(c=>{
      const row = el('div','flex cursor-pointer items-center gap-2 px-2 py-1.5 text-[12px] hover:bg-muted');
      row.appendChild(el('span','min-w-0 flex-1 truncate', c.name || ('UID ' + c.uid)));
      row.appendChild(el('span','shrink-0 text-[10px] tabular-nums text-muted-foreground','UID ' + c.uid));
      row.onmousedown = (ev)=> ev.preventDefault();
      row.onclick = async ()=>{
        hideSug();
        input.value = '';
        tipEl.textContent = '正在加入 ' + (c.name || c.uid) + ' …';
        try{
          const res = await postJSON('/api/list/add?list=' + kind, {value: String(c.uid), kind:'uid'});
          tipEl.textContent = res.note || res.error || '已提交';
          if(res.ok) await loadList(kind, res.note);
        }catch(e){ tipEl.textContent = '加入失败：' + e.message; }
      };
      sug.appendChild(row);
    });
    sug.classList.remove('hidden');
  };
  const runSug = ()=>{
    const kw = input.value.trim();
    if(!kw || /^\d+$/.test(kw)){ hideSug(); return; }
    const my = ++sugSeq;
    api('/api/channels?size=8&q=' + encodeURIComponent(kw)).then(r=>{
      if(my !== sugSeq) return;
      drawSug((r && r.items) || [], kw);
    }).catch(()=>{ if(my === sugSeq){ clear(sug); sug.appendChild(el('div','px-2 py-2 text-[11px] text-destructive','搜索失败')); sug.classList.remove('hidden'); } });
  };
  input.oninput = ()=>{
    if(sugTimer) clearTimeout(sugTimer);
    sugTimer = setTimeout(runSug, 250);
  };
  input.onfocus = ()=>{ if(input.value.trim()) runSug(); };
  input.onblur = ()=> setTimeout(hideSug, 150);

  const doAdd = async ()=>{
    const value = input.value.trim();
    if(!/^\d+$/.test(value)){ tipEl.textContent = '请输入纯数字的 UID 或房间号'; return; }
    add.disabled = true; add.textContent = '添加中…';
    try{
      const res = await postJSON('/api/list/add?list=' + kind,
        {value, kind: typeSel.value});
      tipEl.textContent = res.note || res.error || '已提交';
      if(res.ok){ input.value = ''; hideSug(); await loadList(kind, res.note); }
    }catch(e){ tipEl.textContent = '添加失败：' + e.message; }
    add.disabled = false; add.textContent = addText;
  };
  add.onclick = doAdd;
  input.onkeydown = ev=>{
    if(ev.key !== 'Enter') return;
    // 搜索联想打开时：Enter = 选第一个候选直接加入；否则按纯数字添加
    const firstRow = sug.classList.contains('hidden') ? null : sug.querySelector('div.cursor-pointer');
    if(firstRow && !/^\d+$/.test(input.value.trim())){ firstRow.click(); return; }
    doAdd();
  };
  return {el: card, refs};
}

/* 名单：5 秒轮询里每 10 秒刷一次开播状态就够，避免刷接口 */
async function loadList(kind, msg){
  const L = (REC_LISTS || {})[kind];
  if(!L || !document.body.contains(L.list)) return;
  let d;
  try{ d = await api('/api/list?kind=' + kind); }
  catch(e){ L.tip.textContent = '名单接口不可用'; return; }
  const ts = d.targets || [];
  const nLive = ts.filter(x=>x.live).length;
  L.count.textContent = ts.length + ' 个目标';
  L.live.textContent = nLive + ' 个在播';
  L.tip.textContent = msg || (d.controller_running === false
    ? '规则层未运行：名单不会生效，请点「启动录制」'
    : (d.note || ''));
  clear(L.list);
  if(!ts.length){
    L.list.appendChild(el('div','rounded-lg border border-dashed border-border/60 px-3 py-3 text-center text-[11px] text-muted-foreground',
      kind === 'watch'
        ? '名单为空：上方输入主播 UID 或房间号，添加后即使没关注也会全天盯着'
        : '名单为空：上方输入主播 UID 或房间号，添加后按优先级自动录制'));
    return;
  }
  ts.forEach(t=>{
    const row = el('div','flex flex-wrap items-center gap-2 rounded-lg border border-border/60 bg-card/30 px-3 py-2 text-[11px] text-muted-foreground');
    const st = el('span','size-2 rounded-full','');
    st.style.background = t.live ? 'var(--chart-3)' : 'var(--muted-foreground)';
    st.title = t.live ? '在播' : '未开播';
    row.appendChild(st);
    const bcls = t.live ? (t.recording || kind === 'watch'
        ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
        : 'bg-amber-500/15 text-amber-600 dark:text-amber-400')
      : 'bg-muted text-muted-foreground';
    const btxt = kind === 'watch' ? (t.live ? '录制中' : '监控中')
      : (t.recording ? '录制中' : (t.live ? '在播·待开录' : '未开播'));
    row.appendChild(el('span','rounded px-1.5 py-0.5 text-[10px] font-semibold ' + bcls, btxt));
    row.appendChild(el('span','text-[13px] font-medium text-foreground',
      t.uname || ('UID ' + t.uid)));
    if(t.title && !/^未开播/.test(t.title))
      row.appendChild(el('span','truncate','「' + t.title + '」'));
    if(t.area) row.appendChild(el('span','shrink-0 rounded bg-sky-500/10 px-1.5 py-0.5 text-[10px] text-sky-600 dark:text-sky-400',t.area));
    row.appendChild(el('span','tabular-nums','UID ' + t.uid));
    if(t.room_id) row.appendChild(el('span','tabular-nums','房间 ' + t.room_id));
    if(t.added_at) row.appendChild(el('span','tabular-nums','添加于 ' + fmtDT(t.added_at * 1000)));
    const rm = el('button','ml-auto rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive','移除');
    rm.title = '移出名单，下一轮自动停止录制';
    rm.onclick = async ()=>{
      if(rm.dataset.done) return;
      rm.disabled = true; rm.textContent = '移除中…';
      try{
        const res = await postJSON('/api/list/remove?list=' + kind, {uid: t.uid});
        if(res.ok){ rm.textContent = '已移除'; rm.dataset.done = '1'; await loadList(kind, res.note); }
        else{ rm.textContent = '失败'; rm.disabled = false; }
      }catch(e){ rm.textContent = '失败'; rm.disabled = false; }
    };
    row.appendChild(rm);
    L.list.appendChild(row);
  });
}

async function loadLists(){
  // 只轮询当前显示的名单（非空）；watch 恒在
  const ks = Object.keys(REC_LISTS || {});
  for(const k of ks){
    if(k === 'watch') continue;          // watch 另有一段轮询（REC_WATCH_TICK）
    await loadList(k);
  }
  // watch 卡显示时也要加载目标
  if(REC_LISTS && REC_LISTS.watch) await loadList('watch');
}

async function loadRecorder(){
  const r = REC_REFS;
  if(!r || !document.body.contains(r.stateText)){ clearRecTimer(); return; }
  let d;
  try{ d = await api('/api/recorder'); }
  catch(e){
    clear(r.roomBox); clear(r.feedBox);
    r.stateText.textContent = '接口不可用';
    r.dot.style.background = 'var(--destructive)';
    return;
  }

  const on = !!d.running;
  const ctrlOn = !!(d.controller && d.controller.running);
  // 连接层活着但规则层死了 = 「安静地坏掉」：还在录，但不再寻播/不判下播，
  // 必须用红点显式暴露，不能只报「录制中」。
  r.dot.style.background = on
    ? (ctrlOn ? 'var(--chart-3)' : 'var(--destructive)')
    : 'var(--muted-foreground)';
  r.stateText.textContent = on ? (ctrlOn ? '录制中' : '录制中 · 规则层已停') : '未运行';
  const age = d.heartbeat_age;
  r.sub.textContent = on
    ? (ctrlOn
        ? (age != null ? `连接层 + 规则层正常 · 心跳 ${Math.round(age)}s 前` : '连接层 + 规则层正常')
        : '规则层（controller）不在：仍在录，但不再寻播/判下播、名额不再收敛')
    : (d.has_db ? '点「启动录制」或双击 recorder/启动整套.bat' : '数据库还没生成');

  clear(r.stats);
  r.stats.appendChild(statBlock('今日场次', fmtN(d.today ? d.today.sessions : 0)));
  r.stats.appendChild(statBlock('今日事件', fmtN(d.today ? d.today.events : 0)));
  r.stats.appendChild(statBlock('累计场次', fmtN(d.total ? d.total.sessions : 0)));
  r.stats.appendChild(statBlock('累计事件', fmtN(d.total ? d.total.events : 0)));
  // 链路状态汇总：红(连不上)=历史兜底、黄(伪安静)=实时静默历史在更新 → 显式提示
  const roomsAll = d.rooms || [];
  const feedBad = roomsAll.filter(x=>x.feed_state === 'history' || x.feed_state === 'pending');
  const feedFake = roomsAll.filter(x=>x.feed_state === 'fake_silent');
  if(feedBad.length || feedFake.length){
    const seg = [];
    if(feedBad.length) seg.push(`${feedBad.length} 红·连不上`);
    if(feedFake.length) seg.push(`${feedFake.length} 黄·伪安静`);
    const warn = el('span','text-[11px] font-semibold text-amber-600 dark:text-amber-400',
      `⚠ ${seg.join(' / ')}，正靠历史弹幕兜底`);
    warn.title = [...feedBad, ...feedFake]
      .map(x=>(x.uname || x.room_id) + '：' + (x.feed_note || '实时链路异常')).join('\n');
    r.stats.appendChild(warn);
  }
  if(d.error) r.stats.appendChild(el('span','text-[11px] text-destructive', d.error));

  // 录制名额进度条（监控=橙 优先=玫红 关注=绿 补位=青 寻播=紫，剩余灰）
  clear(r.slotBox);
  const slots = d.slots || {};
  if(slots.max > 0){
    const used = slots.used || 0, max = slots.max || 0;
    const follow = slots.follow || 0, disc = slots.discover || 0;
    const watchSlots = slots.watch || 0;
    const prio = slots.priority || 0, fill = slots.fill || 0;
    const card = el('div','rounded-xl border border-border/60 bg-card/40 p-4');
    const head = el('div','mb-2 flex flex-wrap items-center gap-2');
    head.appendChild(el('span','text-xs font-semibold','录制名额'));
    head.appendChild(el('span','tabular-nums text-[11px] text-muted-foreground', `${used} / ${max}`));
    if(slots.discover_on){
      head.appendChild(el('span','rounded bg-violet-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-violet-600 dark:text-violet-400','主动寻播开启'));
      if(slots.discover_below > 0){
        head.appendChild(el('span','text-[10px] text-muted-foreground',`低于 ${slots.discover_below} 人启动`));
      }
    }else{
      head.appendChild(el('span','text-[10px] text-muted-foreground','主动寻播关闭'));
    }
    card.appendChild(head);

    // 按实际来源动态列出（各名单 + follow:<账号> 合并为「关注」+ watch + discover）
    const bySrc = (slots.by_source && typeof slots.by_source === 'object') ? slots.by_source : {};
    const listLabels = d.list_labels || {};
    // 已创建的名单（后端按 recorder/lists/*.json 给出）：未创建的名单不占图例位置
    const activeKinds = Array.isArray(d.list_active_kinds) ? d.list_active_kinds : null;
    // 归并：follow:<acct> 归到「关注」；其余按来源名
    const srcAgg = {};
    for(const [k, v] of Object.entries(bySrc)){
      const key = k === 'follow' || k.startsWith('follow:') ? 'follow' : k;
      srcAgg[key] = (srcAgg[key] || 0) + (Number(v) || 0);
    }
    // 固定顺序：watch → 已建名单 → 关注 → 寻播
    const listOrder = (activeKinds || []).slice().sort(listKindSort);
    const order = ['watch'].concat(listOrder, ['follow', 'discover']);
    const extra = Object.keys(srcAgg).filter(k => !order.includes(k) && isListKind(k)).sort(listKindSort);
    const lname = (k)=>{
      if(k === 'watch') return '监控';
      if(k === 'discover') return '寻播';
      if(k === 'follow') return '关注';
      return listLabels[k] || defaultListLabel(k);
    };
    // 系统固定层恒显示；名单只在「已创建」或「仍有在录房间」时出现；未知来源有房才出现
    const showKey = (k)=>{
      if(k === 'watch' || k === 'follow' || k === 'discover') return true;
      if(isListKind(k)){
        if(activeKinds) return activeKinds.includes(k) || (srcAgg[k] || 0) > 0;
        return (srcAgg[k] || 0) > 0;
      }
      return (srcAgg[k] || 0) > 0;
    };
    const entries = [];
    order.concat(extra).forEach(k=>{
      if(!showKey(k)) return;
      entries.push({key:k, label:lname(k), n:srcAgg[k] || 0});
    });
    // 无 by_source 时（旧 worker）退化：watch/follow/discover 用旧字段，名单按 activeKinds
    if(!Object.keys(bySrc).length){
      entries.length = 0;
      entries.push({key:'watch', label:'监控', n:watchSlots});
      (activeKinds || []).slice().sort(listKindSort).forEach(k=>{
        entries.push({key:k, label:lname(k), n:Number(slots[k]) || 0});
      });
      entries.push({key:'follow', label:'关注', n:follow});
      entries.push({key:'discover', label:'寻播', n:disc});
    }
    // 每个来源独立配色：用内联真值，CSS 里不一定有对应纯色工具类
    const track = el('div','flex h-2 overflow-hidden rounded-full bg-muted');
    entries.forEach(e=>{
      if(e.n > 0 && max > 0){
        const seg = el('div');
        seg.style.width = (e.n / max * 100) + '%';
        seg.style.backgroundColor = sourceHex(e.key);
        track.appendChild(seg);
      }
    });
    card.appendChild(track);
    const legend = el('div','mt-1.5 flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground');
    entries.forEach(e=>{
      const dot = el('span','inline-block size-2 rounded-full');
      dot.style.backgroundColor = sourceHex(e.key);
      legend.append(dot, el('span','',`${e.label} ${e.n}`));
    });
    card.appendChild(legend);
    // 多账号：每个账号一行负载（在录/上限，熔断/停用提示）；无账号数据时不显示
    const accts = Array.isArray(d.accounts) ? d.accounts : [];
    if(accts.length > 0){
      const box = el('div','mt-2 space-y-1');
      accts.forEach(a=>{
        const uid = String(a.uid || a.id || '');
        const nm = (a.name && a.name !== uid) ? (a.name + '（' + uid + '）') : (uid || '账号');
        const row = el('div','flex items-center gap-2 text-[11px]');
        row.appendChild(el('span','font-medium', nm));
        const cap = a.max_rooms > 0 ? `${a.active || 0} / ${a.max_rooms}` : `${a.active || 0} / ∞`;
        row.appendChild(el('span','tabular-nums text-muted-foreground', cap));
        if(a.follow_enabled === false)
          row.appendChild(el('span','rounded bg-muted px-1 text-[10px] text-muted-foreground','不参与关注'));
        if(!a.enabled) row.appendChild(el('span','rounded bg-muted px-1 text-[10px]','停用'));
        else if(a.risked) row.appendChild(el('span','rounded bg-destructive/15 px-1 text-[10px] text-destructive','熔断中'));
        else if(!a.cookie_set) row.appendChild(el('span','rounded bg-amber-500/15 px-1 text-[10px] text-amber-600','无 Cookie'));
        box.appendChild(row);
      });
      card.appendChild(box);
    }
    r.slotBox.appendChild(card);
  }

  // 寻播进度（四类来源各一块：倒计时 + 上次抓到的房间）
  drawDiscover(r.discBox, d);

  // 正在录制
  clear(r.roomBox);
  // 链路状态 → 五色房间卡（2026-12-18）：
  //   绿 realtime 活跃 / 灰 connecting 排队重连 / 蓝 silent 真安静
  //   黄 fake_silent 伪安静（连着但实时静默、历史在更新）/ 红 history 连不上
  const FEED_META = {
    realtime:    {label:'REC',    tag:'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400', edge:'#10b981', tip:'实时弹幕正常'},
    connecting:  {label:'连接中',  tag:'bg-slate-500/15 text-slate-500 dark:text-slate-400',       edge:'#94a3b8', tip:'排队 / 重连中，尚未连上弹幕服务器'},
    disconnected:{label:'连接中',  tag:'bg-slate-500/15 text-slate-500 dark:text-slate-400',       edge:'#94a3b8', tip:'连接断开，正在重连'},
    silent:      {label:'安静',    tag:'bg-blue-500/15 text-blue-600 dark:text-blue-400',          edge:'#3b82f6', tip:'连上但未收到实时弹幕，历史接口也无新弹幕——确实安静的直播间'},
    fake_silent: {label:'伪安静',  tag:'bg-amber-500/15 text-amber-600 dark:text-amber-400',       edge:'#eab308', tip:'连着弹幕服务器，但实时几乎没更新，历史弹幕反而在更新'},
    history:     {label:'WRONG',  tag:'bg-destructive/15 text-destructive',                       edge:'var(--destructive)', tip:'连不上弹幕服务器，正靠历史弹幕续命'},
    pending:     {label:'WRONG',  tag:'bg-destructive/15 text-destructive',                       edge:'var(--destructive)', tip:'实时链路异常，正在切换到历史弹幕'},
  };
  const feedMeta = st => FEED_META[st] || FEED_META.realtime;
  const rooms = d.rooms || [];
  const rv = REC_VIEW || {cover:false, cols:'single'};
  const rmulti = rv.cols === 'multi';
  // 来源 key 归一：follow:* 合并成 follow；其余保持（名单名 / fill / discover / watch）
  const srcKey = x => {
    const s0 = String((x && x.source) || '');
    if(s0 === 'follow' || s0.startsWith('follow:')) return 'follow';
    return s0 || 'follow';
  };
  // 来源显示名
  const srcLabel = k => {
    if(k === 'watch') return '监控';
    if(k === 'discover') return '寻播';
    if(k === 'follow') return '关注';
    if(k === 'fill') return '补位';
    return (d.list_labels && d.list_labels[k]) || defaultListLabel(k);
  };
  // 可选筛选项：本次在录房间实际出现的来源（按固定顺序：监控 → 名单 → 关注 → 寻播）+ 空的已建名单不显示
  const srcCount = new Map();
  rooms.forEach(x=>{ const k = srcKey(x); srcCount.set(k, (srcCount.get(k) || 0) + 1); });
  // 清理失效的已选（来源已不在本次房间里也保留？不——保留用户选中的，但显示时只列存在项）
  const filterKeys = Array.from(srcCount.keys()).sort((a, b)=>{
    const w = k => k === 'watch' ? 0 : (k === 'follow' ? 90 : (k === 'discover' ? 95 : (k === 'fill' ? 80 : 10)));
    return w(a) - w(b) || String(srcLabel(a)).localeCompare(String(srcLabel(b)), 'zh');
  });
  const filterOn = REC_FILTER.sources.size > 0;
  const shownRooms = filterOn ? rooms.filter(x=> REC_FILTER.sources.has(srcKey(x))) : rooms;
  const head = el('div','mb-2 flex flex-wrap items-center gap-2');
  head.appendChild(el('span','text-xs font-semibold','正在录制'));
  head.appendChild(el('span','text-[11px] text-muted-foreground', `${filterOn ? shownRooms.length + ' / ' + rooms.length : rooms.length} 个直播间`));
  const vw = viewSwitch('recorder', rv, ()=>{ loadRecorder(); });
  vw.classList.add('ml-auto');
  head.appendChild(vw);
  r.roomBox.appendChild(head);
  // 五色图例 + 各状态直播间个数：悬停色块看每种状态的准确含义
  const feedCount = st => rooms.filter(x=>x.feed_state === st).length;
  const legend = el('div','mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted-foreground');
  [['realtime',['realtime'],'绿 活跃'],
   ['connecting',['connecting','disconnected'],'灰 排队/重连'],
   ['silent',['silent'],'蓝 真安静'],
   ['fake_silent',['fake_silent'],'黄 伪安静'],
   ['history',['history','pending'],'红 连不上']].forEach(([st,keys,txt])=>{
    const m = FEED_META[st];
    const n = keys.reduce((a,k)=>a + feedCount(k), 0);
    const dot = el('span','inline-block mr-1 rounded-sm','');
    dot.style.cssText = `display:inline-block;width:8px;height:8px;border-radius:2px;background:${m.edge};vertical-align:middle`;
    const it = el('span','inline-flex items-center gap-1','');
    it.appendChild(dot);
    it.appendChild(document.createTextNode(txt));
    it.appendChild(el('span','font-semibold tabular-nums text-foreground', String(n)));
    it.title = m.tip + '（' + n + ' 个直播间）';
    legend.appendChild(it);
  });
  r.roomBox.appendChild(legend);
  // 按名单/来源筛选（可多选）：胶囊按钮；点一下加入/移除，空 = 全部
  if(rooms.length && filterKeys.length >= 1){
    const fbar = el('div','rec-filter mb-2');
    const fh = el('div','rec-filter-title','按来源筛选（可多选）');
    fbar.appendChild(fh);
    filterKeys.forEach(k=>{
      const n = srcCount.get(k) || 0;
      const on = REC_FILTER.sources.has(k);
      const b = el('button', 'rec-chip' + (on ? ' on' : ''));
      const dot = el('i', 'rec-chip-dot');
      dot.style.background = sourceHex(k);
      b.append(dot, document.createTextNode(srcLabel(k)), el('span','rec-chip-n', String(n)));
      b.title = '只看来自「' + srcLabel(k) + '」的直播间（' + n + ' 个）；再点取消';
      b.onclick = ()=>{
        if(REC_FILTER.sources.has(k)) REC_FILTER.sources.delete(k); else REC_FILTER.sources.add(k);
        loadRecorder();
      };
      fbar.appendChild(b);
    });
    if(filterOn){
      const clr = el('button','rec-chip rec-chip-clear','清除筛选');
      clr.onclick = ()=>{ REC_FILTER.sources.clear(); loadRecorder(); };
      fbar.appendChild(clr);
    }
    r.roomBox.appendChild(fbar);
  }
  if(!shownRooms.length){
    r.roomBox.appendChild(emptyBox(rooms.length
      ? '没有符合筛选条件的直播间（已选：' + Array.from(REC_FILTER.sources).map(srcLabel).join('、') + '）'
      : (on ? '当前没有在播的监控 / 关注主播' : '录制端未运行')));
  }else{
    const list = el('div', rmulti ? 'view-grid' : 'flex flex-col gap-1.5');
    shownRooms.forEach(x=>{
      // 五种链路状态 → 整卡上色（红连不上 / 绿活跃 / 灰排队 / 蓝真安静 / 黄伪安静）
      const fm = feedMeta(x.feed_state);
      const feedBroken = x.feed_state === 'history' || x.feed_state === 'pending';
      const feedKnown = !!x.feed_state && !!FEED_META[x.feed_state];
      const feedTinted = feedKnown && x.feed_state !== 'realtime';
      // 整卡按状态染色：realtime 也要走这里（绿色卡片），之前只看 feedTinted 导致绿色从未上色
      const cardCls = rmulti
        ? 'cursor-pointer rounded-lg border border-border/60 bg-card/30 p-2.5 hover:bg-muted/40 flex flex-col gap-2'
        : (rv.cover
            ? 'cursor-pointer rounded-lg border border-border/60 bg-card/30 p-2.5 hover:bg-muted/40 flex flex-col gap-2 sm:flex-row sm:items-start'
            : 'block cursor-pointer rounded-lg border border-border/60 bg-card/30 px-3 py-2 hover:bg-muted/40');
      const card = el('div', cardCls);
      if(feedKnown){
        card.style.borderColor = fm.edge;
        card.style.boxShadow = 'inset 0 0 0 1px ' + fm.edge;
        card.style.background = 'color-mix(in srgb, ' + fm.edge + ' 8%, var(--card))';
        card.title = x.feed_note || fm.tip;
      }
      card.onclick = ()=> { location.hash = '#/rec/' + x.live_key; };
      // 封面（有封面开关打开才显示；外链由 biliImg 走 /api/img 代理兜底）
      if(rv.cover){
        const cov = el('div', rmulti ? 'cover' : 'cover sm-wide');
        if(x.cover){
          const img = biliImg(x.cover, x.title || '');
          img.addEventListener('error', ()=>{
            if(img.dataset.proxied || !/^https?:\/\//.test(x.cover)){
              img.remove();
              if(!cov.querySelector('.ph')) cov.appendChild(el('div','ph','无封面'));
            }
          });
          cov.appendChild(img);
        }else{
          cov.appendChild(el('div','ph','无封面'));
        }
        card.appendChild(cov);
      }
      // 信息列：第一行徽标/昵称/统计/操作，第二行固定单行标题——标题再长也只截断，
      // 不会把这一行挤到换行导致各卡片高度差一行（2026-12-18）
      const info = el('div','flex min-w-0 flex-1 flex-col gap-1');
      const line = el('div','flex min-w-0 flex-wrap items-center gap-2 text-[11px] text-muted-foreground');
      const watchIdle = x.source === 'watch' && /未开播/.test(x.title || '');
      // 徽标文案：异常态优先用状态名（WRONG/伪安静/安静/连接中），活跃时保留 REC / 监控中
      const recLabel = feedTinted ? fm.label : (watchIdle ? '监控中' : 'REC');
      const recTag = el('span','rounded px-1.5 py-0.5 text-[10px] font-semibold '
        + (feedTinted ? fm.tag
            : (watchIdle
                ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400')),
        recLabel);
      if(feedTinted) recTag.title = x.feed_note || fm.tip;
      line.appendChild(recTag);
      if(x.source === 'watch'){
        const bd = el('span','rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-600 dark:text-amber-400','监控');
        bd.title = '该直播间在 24 小时常驻监控名单里，未开播也保持连接';
        line.appendChild(bd);
      }
      // 靠历史弹幕续命的两态补一个说明徽标（红=连不上 / 黄=伪安静）；悬停看原因
      if(x.feed_state === 'history' || x.feed_state === 'pending'
         || x.feed_state === 'fake_silent'){
        const fb = el('span','rounded px-1.5 py-0.5 text-[10px] font-semibold ' + fm.tag,
          x.feed_state === 'fake_silent' ? '历史弹幕在更新' : '实时异常·历史兜底');
        fb.title = x.feed_note || fm.tip;
        line.appendChild(fb);
      }
      if(isListKind(x.source) && x.source !== 'fill'){
        // 多名单系统的普通成员：徽标 = 名单名（自定义名优先），配色与名额图例一一对应
        const bd = el('span','rounded px-1.5 py-0.5 text-[10px] font-semibold ' + listSoftClass(x.source));
        bd.style.backgroundColor = sourceHex(x.source) + '1a';
        bd.style.color = sourceHex(x.source);
        bd.textContent = (REC_LIST_META.labels && REC_LIST_META.labels[x.source])
          || defaultListLabel(x.source);
        bd.title = '来自名单「' + bd.textContent + '」（优先级见录制页「录制优先级」）';
        line.appendChild(bd);
      }
      if(x.source === 'fill'){
        const bd = el('span','rounded bg-teal-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-teal-600 dark:text-teal-400');
        bd.textContent = '补位';
        bd.title = '在「补位」名单里：只在前几档都录满、还有空位时才录';
        line.appendChild(bd);
      }
      if(x.source === 'discover'){
        const bd = el('span','rounded bg-violet-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-violet-600 dark:text-violet-400');
        bd.textContent = '寻播';
        bd.title = '该直播间是主动寻播自动找到的';
        line.appendChild(bd);
      }
      if(x.source === 'follow' || String(x.source || '').startsWith('follow:')){
        const bd = el('span','rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-600 dark:text-emerald-400');
        bd.textContent = '关注';
        bd.title = '来自关注列表（' + x.source + '）';
        line.appendChild(bd);
      }
      if(x.uid){
        const nm = a('#/channel/' + x.uid, 'text-[13px] font-medium text-info hover:underline', x.uname || ('room ' + x.room_id));
        nm.title = '查看主播主页';
        nm.onclick = ev=> ev.stopPropagation();
        line.appendChild(nm);
      } else {
        line.appendChild(el('span','text-[13px] font-medium text-foreground', x.uname || ('room ' + x.room_id)));
      }
      // 分区（「虚拟主播/虚拟日常」）：主分区浅色 + 子分区深一点，方便一眼看出在录什么区
      if(x.area){
        const parts = String(x.area).split('/');
        const ar = el('span','shrink-0 rounded bg-sky-500/10 px-1.5 py-0.5 text-[10px] text-sky-600 dark:text-sky-400');
        ar.textContent = parts.filter(Boolean).join(' / ');
        ar.title = '直播分区';
        line.appendChild(ar);
      }
      line.appendChild(el('span','tabular-nums','已录 ' + fmtN(x.events) + ' 条'));
      if(x.server_start) line.appendChild(el('span','tabular-nums','开播 ' + fmtDT(x.server_start * 1000)));
      // 操作按钮：重启录制（重连救回实时弹幕）+ 停止（所有房间）+ 拉黑（寻播房间）
      const acts = el('div','ml-auto flex shrink-0 items-center gap-1');
      const rst = el('button','rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-muted');
      rst.textContent = '重启录制';
      rst.title = '断开当前弹幕连接并重新建立（不结束场次、不丢弹幕，约 2 秒生效）；用于伪安静/静默房间救回实时弹幕';
      rst.onclick = async ev=>{
        ev.stopPropagation();
        if(rst.dataset.done) return;
        rst.disabled = true; rst.textContent = '重启中…';
        try{
          const res = await api('/api/recorder/reconnect', {method:'POST',
            body: JSON.stringify({room_id: x.room_id})});
          if(res.ok){
            rst.textContent = '✓ 已重启';
            rst.dataset.done = '1';
            setTimeout(()=>loadRecorder(), 2500);
          }else{
            rst.textContent = '失败'; rst.disabled = false;
            alert((res && res.error) || '重启失败');
          }
        }catch(e){
          rst.textContent = '失败'; rst.disabled = false;
          alert('重启失败：' + (e.message || e));
        }
      };
      acts.appendChild(rst);
      const stp = el('button','rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive');
      stp.textContent = '停止录制';
      stp.title = '立即结束这场并归档；之后这个直播间再开播也不录，直到点「恢复录制」';
      stp.onclick = async ev=>{
        ev.stopPropagation();
        if(stp.dataset.done) return;
        const nm = x.uname || ('room ' + x.room_id);
        if(!confirm('停止录制「' + nm + '」？\n\n会立即结束并归档这一场；之后它再开播也不会录，'
                    + '要恢复请到列表下方「已手动停止」里点「恢复录制」。')) return;
        stp.disabled = true; stp.textContent = '停止中…';
        try{
          const res = await api('/api/recorder/room/stop', {method:'POST',
            body: JSON.stringify({room_id: x.room_id, uid: x.uid, uname: x.uname, title: x.title})});
          if(res.ok){
            stp.textContent = '✓ 已停止';
            stp.dataset.done = '1';
            setTimeout(()=>loadRecorder(), 900);
          }else{
            stp.textContent = '失败'; stp.disabled = false;
            alert((res && res.error) || '停止失败');
          }
        }catch(e){
          stp.textContent = '失败'; stp.disabled = false;
          alert('停止失败：' + (e.message || e));
        }
      };
      acts.appendChild(stp);
      // 寻播房间的拉黑：按 uid 进寻播黑名单（影响这个主播以后所有寻播）
      if(x.source === 'discover' && x.uid){
        const bl = el('button','rounded border border-border/60 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive');
        bl.textContent = '拉黑';
        bl.title = '立即停止这场录制，并把该主播加入寻播黑名单（之后不再主动录制）';
        bl.onclick = async ev=>{
          ev.stopPropagation();
          if(bl.dataset.done) return;
          bl.disabled = true; bl.textContent = '拉黑中…';
          try{
            const res = await api('/api/recorder/blacklist', {
              method:'POST', body: JSON.stringify({uid: x.uid, room_id: x.room_id})});
            if(res.ok){
              bl.textContent = '✓ 已拉黑';
              bl.dataset.done = '1';
              bl.disabled = true;
              setTimeout(()=>loadRecorder(), 900);
            }else{
              bl.textContent = '失败';
              bl.disabled = false;
            }
          }catch(e){
            bl.textContent = '失败';
            bl.disabled = false;
          }
        };
        acts.appendChild(bl);
      }
      // 当前录制用账号 + 切换按钮（多账号时）：显示 x.account，可切到其它启用且有 Cookie 的账号
      const recAcct = String(x.account || '');
      if(recAcct){
        const acctList = Array.isArray(d.accounts) ? d.accounts : [];
        const acctMeta = acctList.find(a=>String(a.uid || a.id || '') === recAcct);
        const acctName = (acctMeta && acctMeta.name && acctMeta.name !== recAcct)
          ? acctMeta.name : recAcct;
        const badge = el('span','rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground',
                         '号: ' + acctName);
        badge.title = '当前录制使用的账号（B站 UID ' + recAcct + '）';
        badge.onclick = ev=>ev.stopPropagation();
        line.appendChild(badge);
        const usable = acctList.filter(a=>a.enabled !== false
          && String(a.uid || a.id || '')
          && a.cookie_set !== false);
        if(usable.length > 1){
          const sel = document.createElement('select');
          sel.className = 'rounded border border-border/60 bg-transparent px-1 py-0.5 text-[10px] text-muted-foreground';
          sel.title = '切换这个直播间使用的录制账号（不换场次，约 2 秒生效；会先补一段历史弹幕）';
          usable.forEach(a=>{
            const uid = String(a.uid || a.id || '');
            const nm = (a.name && a.name !== uid) ? (a.name + ' ' + uid) : uid;
            const o = document.createElement('option');
            o.value = uid; o.textContent = nm;
            if(uid === recAcct) o.selected = true;
            sel.appendChild(o);
          });
          sel.onclick = ev=>ev.stopPropagation();
          sel.onchange = async ev=>{
            ev.stopPropagation();
            const to = sel.value;
            if(to === recAcct) return;
            sel.disabled = true;
            try{
              const res = await api('/api/recorder/switch-account', {method:'POST',
                body: JSON.stringify({room_id: x.room_id, account: to})});
              if(res.ok){
                setTimeout(()=>loadRecorder(), 1200);
              }else{
                sel.disabled = false;
                alert((res && res.error) || '切换账号失败');
              }
            }catch(err){
              sel.disabled = false;
              alert('切换账号失败：' + (err.message || err));
            }
          };
          line.appendChild(sel);
        }
      }
      line.appendChild(acts);
      info.appendChild(line);
      // 标题独立一行，始终占固定高度、超长省略：卡片高度不再随标题长短差一行
      const ttl = el('div','w-full truncate text-[11px] text-muted-foreground',
        x.title ? '「' + x.title + '」' : '');
      ttl.style.minHeight = '1.05rem';
      ttl.style.lineHeight = '1.05rem';
      if(x.title) ttl.title = x.title;
      info.appendChild(ttl);
      card.appendChild(info);
      list.appendChild(card);
    });
    if(rmulti) list.style.alignItems = 'stretch';   // 多列同一行卡片等高，视觉齐整
    r.roomBox.appendChild(list);
  }

  // 已手动停止录制的直播间：还在名单里就不会再开录，这里可以恢复
  const exRooms = d.excluded || [];
  if(exRooms.length){
    const h2 = el('div','mb-2 mt-4 flex items-center gap-2');
    h2.appendChild(el('span','text-xs font-semibold','已手动停止'));
    h2.appendChild(el('span','text-[11px] text-muted-foreground', exRooms.length + ' 个直播间（不会自动开录）'));
    r.roomBox.appendChild(h2);
    const l2 = el('div','flex flex-col gap-1.5');
    exRooms.forEach(e=>{
      const c = el('div','flex flex-wrap items-center gap-2 rounded-lg border border-dashed border-border/60 bg-muted/20 px-3 py-2 text-[11px] text-muted-foreground');
      c.appendChild(el('span','rounded bg-destructive/10 px-1.5 py-0.5 text-[10px] font-semibold text-destructive','不录制'));
      if(e.uid){
        c.appendChild(a('#/channel/' + e.uid, 'text-[12px] font-medium text-info hover:underline',
          e.uname || ('room ' + e.room_id)));
      }else{
        c.appendChild(el('span','text-[12px] font-medium text-foreground', e.uname || ('room ' + e.room_id)));
      }
      if(e.title) c.appendChild(el('span','truncate','「' + e.title + '」'));
      if(e.at) c.appendChild(el('span','text-[10px] text-muted-foreground/70','停止于 ' + String(e.at).replace('T',' ')));
      const rs = el('button','ml-auto rounded border border-border/60 px-2 py-0.5 text-[10px] hover:bg-muted','恢复录制');
      rs.title = '从「不录制」名单里移除，按原来的规则重新录制';
      rs.onclick = async ev=>{
        ev.stopPropagation();
        rs.disabled = true; rs.textContent = '恢复中…';
        try{
          const res = await api('/api/recorder/room/resume', {method:'POST',
            body: JSON.stringify({room_id: e.room_id, uid: e.uid})});
          if(res.ok){ rs.textContent = '✓ 已恢复'; setTimeout(()=>loadRecorder(), 800); }
          else { rs.textContent = '失败'; rs.disabled = false; }
        }catch(err){ rs.textContent = '失败'; rs.disabled = false; }
      };
      c.appendChild(rs);
      l2.appendChild(c);
    });
    r.roomBox.appendChild(l2);
  }

  // 最近弹幕
  clear(r.feedBox);
  const fh = el('div','mb-2 flex items-center gap-2');
  fh.appendChild(el('span','text-xs font-semibold','最近互动'));
  fh.appendChild(el('span','text-[11px] text-muted-foreground','最新 20 条'));
  r.feedBox.appendChild(fh);
  const recent = d.recent || [];
  if(!recent.length){
    r.feedBox.appendChild(emptyBox('还没有录到内容'));
  }else{
    const list = el('div','flex flex-col gap-1');
    recent.forEach(x=>{
      const row = el('div','flex flex-wrap items-center gap-2 rounded border border-border/40 bg-card/20 px-2.5 py-1.5 text-[11px]');
      const tp = el('span','shrink-0 font-semibold', REC_TYPE[x.type] || String(x.type));
      tp.style.color = TYPE_COLOR[x.type] || 'var(--muted-foreground)';
      row.appendChild(tp);
      row.appendChild(el('span','tabular-nums text-muted-foreground', fmtDT(x.ts)));
      if(x.channel) row.appendChild(el('span','text-info', x.channel));
      if(x.uname) row.appendChild(el('span','text-muted-foreground', x.uname));
      if(x.emoji || x.emoji_map || x.message){
        const m = el('span','min-w-0');
        fillMessage(m, x);
        row.appendChild(m);
      }
      list.appendChild(row);
    });
    r.feedBox.appendChild(list);
  }
  if(++REC_WATCH_TICK % 2 === 0) loadLists();
}

/* ---------- 单场录制详情（边录边看） ---------- */
let RL_TIMER = null, RL_REFS = null;

/* 弹幕区的「锁定阅读位置」：
   列表最新在上，每 4 秒刷一次。用户往下翻看旧弹幕时，新弹幕插到最前面会把正在看的
   几行顶走（"闪一下"）。v1 用整表重绘 + 事后 scrollBy 补救，闪得更明显——因为整表重建
   会让 500 个节点全部销毁重建，位移发生在补偿之前。现在：
     1) 头部只建一次，之后只改文本（重建头部（含异步盲盒块）本身就会顶一下列表）；
     2) 列表只插新增的几条，已有的行一棵 DOM 都不动；
     3) 一轮的所有改动做完后，一次性把「视口顶部那条弹幕」补回原来的纵坐标。
   三步都在同一个同步任务里完成，浏览器只会提交一帧，看到的就是"内容没动、上面多了新弹幕"。*/
const RL_VIEW = {newN:0, total:0, chip:null, onScroll:null, followSeq:0};

function rlScrollTop(){
  const st = document.scrollingElement || document.documentElement;
  return st ? st.scrollTop : (window.scrollY || 0);
}
function rlScrolled(){ return rlScrollTop() > 4; }

function rlRows(list){
  return list ? Array.from(list.querySelectorAll('[data-k]')) : [];
}
// 视口顶部往下第一条还露着的弹幕 = 用户正在看的那一片的起点
function rlCaptureAnchor(list){
  const rows = rlRows(list);
  if(!rows.length) return null;
  const i = rows.findIndex(x=> x.getBoundingClientRect().bottom > 0);
  const idx = i < 0 ? 0 : i;
  return { k: rows[idx].dataset.k, idx, top: rows[idx].getBoundingClientRect().top };
}
/* 立刻滚动 / 立刻跳顶，绕开 CSS 的平滑滚动。
   site.css 里有 html{scroll-behavior:smooth}，直接 window.scrollBy() 会被当成平滑滚动：
   内容先被新弹幕顶下去，再用 300ms 慢慢"动画"滚回来——这就是"顶下去又拉回来"的元凶。
   做法：滚动前把 html 的 scroll-behavior 临时压成 auto（= 程序化滚动立即执行），滚完再还原。
   不依赖 behavior:'instant' 的浏览器支持，老内核也稳。 */
function rlInstantScroll(fn){
  const h = document.documentElement;
  const old = h.style.scrollBehavior;
  h.style.scrollBehavior = 'auto';
  void h.offsetHeight;                   // 强制生效，否则这句样式还排在滚动后面
  try{ fn(); }
  finally{ h.style.scrollBehavior = old; }
}
function rlScrollBy(delta){
  if(!delta) return;
  rlInstantScroll(()=> window.scrollBy(0, delta));
}
function rlScrollTopTo0(){
  rlInstantScroll(()=> window.scrollTo(0, 0));
}

// 可重复调用：每次都把锚点那条顶回刷新前的位置（头部异步长高也能再校正一次）
function rlRestoreAnchor(list, anchor, oldLen){
  if(!anchor) return;
  const rows = rlRows(list);
  if(!rows.length) return;
  let row = rows.find(x=> x.dataset.k === anchor.k);
  if(!row){
    // 锚点那条已经滚出 500 条窗口：按新增条数平移，尽量保住相对位置
    const shift = Math.max(0, rows.length - oldLen);
    row = rows[Math.min(rows.length - 1, anchor.idx + shift)];
  }
  // 取整：行高常常带小数，滚一个 35.36px 会让 scrollTop 停在非整数上，
  // 文字落在半像素处重新抗锯齿，看起来就是"每次刷新轻轻抖一下"。
  const delta = Math.round(row.getBoundingClientRect().top - anchor.top);
  if(Math.abs(delta) >= 1) rlScrollBy(delta);
}
function rlPaintChip(){
  const c = RL_VIEW.chip;
  if(!c) return;
  if(RL_VIEW.newN > 0 && rlScrolled()){
    c.textContent = '↑ ' + RL_VIEW.newN + ' 条新弹幕';
    c.title = '点这里回到最新（继续自动跟随）';
    c.style.display = 'block';
  }else{
    c.style.display = 'none';
  }
}

// 把最后一次拉到的弹幕整表铺回列表。只在「回到最新」时用：那一刻已经不在读旧弹幕了，
// 整表重建不会打扰任何人。
function rlFlushList(){
  const r = RL_REFS;
  if(!r) return;
  const items = r.items || [];
  clear(r.list);
  r.rows = [];
  if(!items.length){ r.list.appendChild(emptyBox('这场还没录到内容')); return; }
  const frag = document.createDocumentFragment();
  items.forEach(x=> frag.appendChild(mkRecLiveRow(x)));
  r.list.appendChild(frag);
  r.rows = items.map(rlKeyOf);
}

function clearRecLiveTimer(){
  if(RL_TIMER){ clearInterval(RL_TIMER); RL_TIMER = null; }
  if(RL_VIEW.onScroll){ window.removeEventListener('scroll', RL_VIEW.onScroll); RL_VIEW.onScroll = null; }
  RL_VIEW.chip = null;
  RL_REFS = null;
}

async function pageRecLive(key){
  CUR_Q = '';
  clear(app);
  clearRecLiveTimer();

  const back = a('#/recorder', 'mb-3 inline-flex items-center gap-1 text-xs text-info hover:underline', '← 返回录制');
  app.appendChild(back);

  const head = el('div','mb-3 rounded-xl border border-border/60 bg-card/40 p-4');
  head.appendChild(el('div','py-6 text-center text-sm text-muted-foreground','读取中…'));
  app.appendChild(head);
  const list = el('div','flex flex-col gap-1');
  // 关掉浏览器的原生滚动锚定：我们自己算位移，两者同时生效会补两次、反而跳
  list.style.overflowAnchor = 'none';
  app.appendChild(list);

  // built: 头部是否建过（之后只改数字）；rows: 列表里现有的弹幕 key（最新在前）
  const refs = {head, list, key, busy:false, built:false, rows:[], items:[], blindSlot:null, meta:{},
                olderCap: 500, loadingOlder: false, totalSeen: 0};   // 加载更早：已请求到的最旧序号(cap) / 正在加载
  RL_REFS = refs;
  Object.assign(RL_VIEW, {newN:0, total:0, chip:null});

  // 右下角「N 条新弹幕」：锁着位置时新弹幕仍会插进列表（在视口上方，看不见），
  // 角标负责告诉你来了多少条、点一下直接回到最新
  const chip = el('button','rounded-full border border-border/60 bg-primary px-3 py-2 text-[11px] font-semibold text-primary-foreground shadow-lg');
  chip.type = 'button';
  chip.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:50;display:none;cursor:pointer;';
  chip.onclick = ()=>{
    RL_VIEW.newN = 0;
    RL_VIEW.followSeq++;          // 作废在途的那一轮，别补完又把人拽回去
    rlPaintChip();
    rlFlushList();                // 先把积压的新弹幕补进列表，再跳回顶部
    rlScrollTopTo0();             // 同样要 instant，否则平滑滚到一半又进来新弹幕会拧巴
  };
  app.appendChild(chip);
  RL_VIEW.chip = chip;
  // 自己滚回顶部 = 恢复自动跟随，把角标收掉（下一轮刷新会把积压的补上）
  RL_VIEW.onScroll = ()=>{ if(!rlScrolled()){ RL_VIEW.followSeq++; rlPaintChip(); } };
  window.addEventListener('scroll', RL_VIEW.onScroll, {passive:true});

  await loadRecLive();
  RL_TIMER = setInterval(loadRecLiveTick, 4000);
}

async function loadRecLive(){
  const r = RL_REFS;
  if(!r) return;
  // 上一轮还没回来就别叠着发；卡死超过 15 秒就当成丢了
  if(r.busy && Date.now() - (r.busyAt || 0) < 15000) return;
  r.busy = true; r.busyAt = Date.now();
  let d;
  try{ d = await api('/api/recorder/live/' + encodeURIComponent(r.key) + '?limit=500'); }
  catch(e){
    r.busy = false;
    clear(r.head);
    r.head.appendChild(el('h1','text-base font-semibold','读取失败'));
    r.head.appendChild(el('div','mt-1 text-xs text-muted-foreground', e.message));
    clearRecLiveTimer();
    return;
  }
  const s = d.session || {};
  const st = d.stats || {};
  const items = Array.isArray(d.items) ? d.items : [];
  r.items = items;
  // 用户是不是正在翻旧弹幕（不在顶部）？是就锁住位置：新弹幕照常插进列表，
  // 但插完在同一个同步任务里把滚动位置补回去，视野不动。
  const lock = rlScrolled();
  // 整轮改动（头部文字 + 新弹幕插入）只在最后补一次位置，量最准，也不会补两遍
  const anchor = lock ? rlCaptureAnchor(r.list) : null;
  const oldLen = r.rows.length;
  const seq = RL_VIEW.followSeq;

  // ---- 头部：只建一次，之后只改数字 ----
  // 每轮 clear(head) 重建（尤其里面异步长出来的盲盒块）本身就会把下面的列表顶一下，
  // 这是「先顶下去再拉回来」的主要来源，所以改成建一次、之后原地改文本。
  if(!r.built){
    buildRecLiveHead(r, s, st, d, lock);
    r.built = true;
  }else{
    updateRecLiveHead(r, s, st, d, lock);
  }
  loadRecLiveBlind(r, lock);

  // ---- 弹幕列表：最新在上，只插新增的，不动已有的行 ----
  if(!r.rows.length){
    clear(r.list);
    if(!items.length) r.list.appendChild(emptyBox('这场还没录到内容'));
    else{
      const frag = document.createDocumentFragment();
      items.forEach(x=> frag.appendChild(mkRecLiveRow(x)));
      r.list.appendChild(frag);
      r.rows = items.map(rlKeyOf);
    }
  }else{
    const have = new Set(r.rows);
    const fresh = [];
    for(const x of items){
      const k = rlKeyOf(x);
      if(have.has(k)) break;          // 碰到已经渲染过的就停，后面都是旧的
      fresh.push(x);
    }
    if(fresh.length){
      const frag = document.createDocumentFragment();
      fresh.forEach(x=> frag.appendChild(mkRecLiveRow(x)));
      r.list.insertBefore(frag, r.list.firstChild);
      r.rows = fresh.map(rlKeyOf).concat(r.rows);
      // 尾部裁剪：剪掉的在视口下方，不影响位置；但贴到底部时会被 scrollTop 夹住，
      // 所以锁着时放宽上限，回顶部后再收紧到 500
      const oc = r.olderCap || 500;
      // 默认（没点过「加载更早」）依然按 500/3000 裁剪；点过之后不裁——裁掉的旧行再点加载会漏掉一段
      if(oc <= 500){
        const cap = lock ? 3000 : 500;
        while(r.rows.length > cap){
          const rowsNow = r.list.querySelectorAll('[data-k]');
          if(!rowsNow.length) break;
          r.rows.pop();
          r.list.removeChild(rowsNow[rowsNow.length - 1]);   // 只删弹幕行，别碰底部「加载更早」按钮
        }
      }
    }
  }

  // ---- 一次性把位置补回来（头部文字变长 / 新弹幕插入造成的位移都在这里抵消）----
  // 期间点了「回到最新」或自己滚回顶部，就别再补——否则会把人拽回原来的位置
  if(anchor && RL_VIEW.followSeq === seq) rlRestoreAnchor(r.list, anchor, oldLen);

  // ---- 新弹幕计数 ----
  const total = Number(d.total || 0);
  if(RL_VIEW.total && total > RL_VIEW.total) RL_VIEW.newN += total - RL_VIEW.total;
  RL_VIEW.total = total;
  r.totalSeen = total;
  if(!lock) RL_VIEW.newN = 0;         // 在顶部就是自动跟随，不需要"新弹幕"角标
  rlPaintChip();
  rlRenderOlder(r);
  r.busy = false;
}

/* 列表最底部的「加载更早」：默认只拉最新 500 条（最多），更早的按 offset 再拉。
   后端 /api/recorder/live/<key>?offset=&limit= 返回按 ts DESC（最新在前）；
   已加载 r.rows.length 条 → 再要 offset=r.rows.length 的下一批旧弹幕，追加到列表末尾。
   注意 offset 必须用「已加载条数」而不是 rows.length 可能因裁剪变少 —— 所以用 r.olderCap 记录累计。 */
function rlRenderOlder(r){
  if(!r || !r.list) return;
  let bar = r.list.querySelector('.rl-older');
  if(!bar){
    bar = el('div','rl-older mt-2 flex justify-center py-1');
    r.list.appendChild(bar);
  }
  clear(bar);
  const total = r.totalSeen || 0;
  const loaded = r.rows.length;
  const hasMore = total > r.olderCap;      // 还有比已加载更早的
  if(!hasMore){ bar.style.display = 'none'; return; }
  bar.style.display = '';
  const btn = el('button','h-8 rounded-lg border border-border/60 bg-card/40 px-3 text-xs text-muted-foreground hover:bg-muted');
  btn.textContent = r.loadingOlder ? '加载中…' : `加载更早（已显示 ${fmtN(loaded)} / 共 ${fmtN(total)} 条）`;
  btn.disabled = !!r.loadingOlder;
  btn.onclick = ()=> rlLoadOlder(r);
  bar.appendChild(btn);
}

async function rlLoadOlder(r){
  if(!r || r.loadingOlder) return;
  r.loadingOlder = true;
  rlRenderOlder(r);
  const off = r.olderCap || 500;
  const LIM = 500;
  try{
    const d = await api('/api/recorder/live/' + encodeURIComponent(r.key) + '?offset=' + off + '&limit=' + LIM);
    const older = Array.isArray(d.items) ? d.items : [];
    const have = new Set(r.rows);
    const frag = document.createDocumentFragment();
    const add = [];
    for(const x of older){
      const k = rlKeyOf(x);
      if(have.has(k)) continue;
      have.add(k); add.push(k);
      frag.appendChild(mkRecLiveRow(x));
    }
    if(add.length){
      // 追加到列表底部（但要在「加载更早」按钮之前）
      const bar = r.list.querySelector('.rl-older');
      if(bar) r.list.insertBefore(frag, bar); else r.list.appendChild(frag);
      r.rows = r.rows.concat(add);
    }
    r.olderCap = off + older.length;       // 以接口实际返回条数推进
    if(!older.length) r.olderCap = Math.max(r.olderCap, d.total || 0);
    r.totalSeen = Number(d.total || r.totalSeen || 0);
  }catch(e){
    // 失败就保持原样，按钮恢复可点
  }
  r.loadingOlder = false;
  rlRenderOlder(r);
}

/* 一行的身份：刷新时靠它判断这条渲染过没有 */
function rlKeyOf(x){
  return [x.ts, x.type, x.uid, String(x.message || '').slice(0, 60)].join('\u0001');
}

/* 弹幕行（从旧的整表重绘里抽出来，供增量插入复用） */
function mkRecLiveRow(x){
  const row = el('div','flex flex-wrap items-start gap-2 rounded border border-border/40 bg-card/20 px-2.5 py-1.5 text-[12px]');
  row.dataset.k = rlKeyOf(x);
  const tp = el('span','shrink-0 text-[10px] font-semibold leading-5', REC_TYPE[x.type] || String(x.type));
  tp.style.color = TYPE_COLOR[x.type] || 'var(--muted-foreground)';
  row.appendChild(tp);
  row.appendChild(el('span','shrink-0 whitespace-nowrap tabular-nums text-[11px] leading-5 text-muted-foreground',
    fmtShort(x.ts, RL_REFS && RL_REFS.meta && RL_REFS.meta.start_ts)));
  const nm = el('span','shrink-0 text-[11px] leading-5 text-info');
  nm.textContent = x.uname || ('uid ' + x.uid);
  nm.style.cursor = x.uid ? 'pointer' : 'default';
  if(x.uid) nm.onclick = ()=> location.hash = '#/user/' + x.uid;
  nm.title = x.uid ? '点这里查这个人的全部记录' : '';
  row.appendChild(nm);
  const m = el('span','min-w-0 flex-1 leading-5');
  const raw = x.message || '';
  // 录制端把表情图地址存在 emoji 字段（info[0][13].url），备份数据则是 [url] 文本
  const em = x.emoji || (raw.match(/^\[(https?:\/\/[^\]]+)\]$/) || [])[1] || '';
  if(em){
    const pic = biliImg(em, '表情');
    pic.className = 'emj';
    m.appendChild(pic);
  }else if(x.emoji_map && Object.keys(x.emoji_map).length){
    let last = 0;
    const re = /\[([^\[\]]{1,80})\]/g;
    let mm;
    while((mm = re.exec(raw))){
      if(mm.index > last) m.appendChild(document.createTextNode(raw.slice(last, mm.index)));
      const u = x.emoji_map[mm[1]];
      if(u){
        const pic = biliImg(u, mm[1]);
        pic.className = 'emj';
        m.appendChild(pic);
      }else{
        m.appendChild(document.createTextNode(mm[0]));
      }
      last = re.lastIndex;
    }
    if(last < raw.length) m.appendChild(document.createTextNode(raw.slice(last)));
  }else{
    m.textContent = raw;
  }
  row.appendChild(m);
  // 红包（type=14）：显示条件（extra.rp_cond），鼠标悬停看完整信息（类型/价值/人数/条件）
  if(x.type === 14){
    const ex = (x.extra && typeof x.extra === 'object') ? x.extra : null;
    if(ex && ex.rp_cond){
      const cd = el('span','shrink-0 rounded px-1.5 py-0.5 text-[10px] bg-rose-500/10 text-rose-600 dark:text-rose-400');
      cd.textContent = '条件：' + ex.rp_cond;
      cd.title = '红包信息：' + JSON.stringify(ex, null, 0);
      row.appendChild(cd);
    }
  }
  if(x.price) row.appendChild(el('span','shrink-0 text-[11px] text-amber-600 dark:text-amber-400','¥' + Number(x.price).toFixed(2)));
  return row;
}

/* 头部只建一次：之后每轮只改数字，避免重建把下面的列表顶一下 */
function buildRecLiveHead(r, s, st, d, lock){
  clear(r.head);
  r.meta = {};
  r.meta.start_ts = s.start_ts || s.started_at || (s.server_start ? s.server_start * 1000 : 0) || 0;
  const top = el('div','flex flex-wrap items-baseline gap-2');
  const nameEl = s.uid
    ? a('#/channel/' + s.uid, 'text-base font-semibold text-info hover:underline', s.uname || ('room ' + s.room_id))
    : el('h1','text-base font-semibold', s.uname || ('room ' + s.room_id));
  nameEl.title = s.uid ? '查看这个主播的全部场次' : '';
  top.appendChild(nameEl);
  const rec = s.status === 'recording';
  const liveTag = el('span','rounded px-1.5 py-0.5 text-[10px] font-semibold', rec ? '录制中' : '已结束');
  liveTag.style.background = rec ? 'rgba(16,163,74,.15)' : 'rgba(120,120,120,.15)';
  liveTag.style.color = rec ? 'var(--chart-3)' : 'var(--muted-foreground)';
  top.appendChild(liveTag);
  if(s.title) top.appendChild(el('span','text-sm text-muted-foreground', '「' + s.title + '」'));
  r.head.appendChild(top);
  r.meta.liveTag = liveTag;

  const meta = el('div','mt-2 flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground');
  if(s.server_start) meta.appendChild(el('span','tabular-nums','开播 ' + fmtDT(s.server_start * 1000)));
  r.meta.total = el('span','tabular-nums','已录 ' + fmtN(d.total) + ' 条');
  r.meta.users = el('span','tabular-nums','发言 ' + fmtN(st.users) + ' 人');
  meta.append(r.meta.total, r.meta.users);
  if(st.spent){
    r.meta.spent = el('span','tabular-nums text-amber-600 dark:text-amber-400','消费 ' + money(st.spent));
    meta.appendChild(r.meta.spent);
  }
  if(rec){
    r.meta.tip = el('span','text-[11px]', lock ? '每 4 秒刷新 · 已锁定阅读位置' : '每 4 秒自动刷新');
    meta.appendChild(r.meta.tip);
  }
  r.head.appendChild(meta);

  const acts = el('div','mt-3 flex items-center gap-2 border-t border-border/40 pt-3');
  if(s.room_id) acts.appendChild(a('https://live.bilibili.com/' + s.room_id, 'text-[11px] text-info hover:underline', '在 B 站打开直播间 →'));
  r.head.appendChild(acts);

  r.blindSlot = el('div','mt-3');
  r.head.appendChild(r.blindSlot);
}

function updateRecLiveHead(r, s, st, d, lock){
  const m = r.meta || {};
  const set = (node, txt)=>{
    if(node && node.textContent !== txt) node.textContent = txt;
  };
  set(m.total, '已录 ' + fmtN(d.total) + ' 条');
  set(m.users, '发言 ' + fmtN(st.users) + ' 人');
  set(m.spent, '消费 ' + money(st.spent));
  set(m.tip, lock ? '每 4 秒刷新 · 已锁定阅读位置' : '每 4 秒自动刷新');
  if(m.liveTag){
    const rec = s.status === 'recording';
    const txt = rec ? '录制中' : '已结束';
    if(m.liveTag.textContent !== txt){
      m.liveTag.textContent = txt;
      m.liveTag.style.background = rec ? 'rgba(16,163,74,.15)' : 'rgba(120,120,120,.15)';
      m.liveTag.style.color = rec ? 'var(--chart-3)' : 'var(--muted-foreground)';
    }
  }
}

/* 本场盲盒盈亏：只在没锁阅读位置时更新（更新可能改变高度，会把弹幕顶一下） */
async function loadRecLiveBlind(r, lock){
  if(lock) return;                    // 锁着就别动结构，也别白跑接口
  try{
    const b = await api('/api/blind?live=' + encodeURIComponent(r.key) + '&top=4');
    const slot = r.blindSlot;
    if(!slot || !document.body.contains(slot)) return;
    clear(slot);
    if(!b || !b.summary || !b.summary.count) return;
    const sm = b.summary;
    const wrap = el('div','rounded-lg border border-border/40 bg-muted/20 px-3 py-2');
    const line = el('div','flex flex-wrap items-center gap-3 text-[11px] tabular-nums');
    line.appendChild(el('span','font-semibold text-foreground','本场盲盒 ' + sm.count + ' 次'));
    line.appendChild(el('span','text-muted-foreground','开出 ' + money(sm.gift_value)));
    line.appendChild(el('span','text-muted-foreground','实付 ' + money(sm.paid_value)));
    const pf = el('span','font-semibold', (sm.profit > 0 ? '+' : '') + money(sm.profit));
    pf.style.color = sm.profit > 0 ? '#e5484d' : (sm.profit < 0 ? '#30a46c' : '');
    line.appendChild(pf);
    wrap.appendChild(line);
    const seen = new Map();
    [...(b.users_gain || []), ...(b.users_loss || [])].forEach(u=>{
      if(!seen.has(u.uid)) seen.set(u.uid, u);
    });
    const users = [...seen.values()].sort((x, y)=> y.profit - x.profit).slice(0, 4);
    if(users.length){
      const ul = el('div','mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px]');
      users.forEach(u=>{
        const it = el('span','flex items-center gap-1');
        const nm = el('span','text-info', u.uname || ('uid ' + u.uid));
        nm.style.cursor='pointer'; nm.onclick = ()=> location.hash = '#/user/' + u.uid;
        const pv = el('span','tabular-nums', (u.profit > 0 ? '+' : '') + money(u.profit));
        pv.style.color = u.profit > 0 ? '#e5484d' : (u.profit < 0 ? '#30a46c' : '');
        it.append(nm, pv);
        ul.appendChild(it);
      });
      wrap.appendChild(ul);
    }
    slot.appendChild(wrap);
  }catch(e){}
}

/* ---------- 导入 / 导出（#/transfer） ----------
   导出：把一场或多场打成「场次目录」（场次信息 + 封面 + 若干格式的互动数据），
         落成 zip 下载或直接写进磁盘某个目录 —— 结构与 backup/ 一致，能整场搬走。
   导入：拖 zip / 选文件 / 选文件夹 / 填本机路径，先探测（只读）再执行，
         自动认 parquet / jsonl(.gz) / msgpack / csv / xml 与四种目录结构。 */
const TR_FMTS = [
  ['msgpack','msgpack（官方格式·表情带图）', true],
  ['jsonlgz','JSONL.GZ（归档同款）', true],
  ['parquet','Parquet（索引同款）', true],
  ['jsonl','JSONL（明文）', false],
  ['csv','CSV（Excel）', false],
  ['txt','纯文本', false],
  ['xml','XML（录播姬兼容）', false],
];
const TR = {channels:[], uid:'', sessions:[], picked:new Set(), q:'', onlyDone:true,
            token:'', replay:'', units:[], probeRoot:'', busy:false, lastFolder:''};

function trCard(title, sub){
  const box = el('section','rounded-xl border border-border/60 bg-card/30 p-3 sm:p-4');
  const head = el('div','mb-3 flex flex-wrap items-baseline gap-2');
  head.appendChild(el('h2','text-sm font-semibold text-foreground', title));
  if(sub) head.appendChild(el('span','text-[11px] text-muted-foreground', sub));
  box.appendChild(head);
  return box;
}

function trCheck(label, checked, onChange, hint){
  const wrap = el('label','flex cursor-pointer select-none items-center gap-1.5 text-xs text-foreground/90');
  const cb = el('input','size-3.5 accent-[var(--primary)]');
  cb.type = 'checkbox'; cb.checked = !!checked;
  cb.onchange = ()=> onChange(cb.checked);
  wrap.appendChild(cb);
  wrap.appendChild(el('span', null, label));
  if(hint) wrap.appendChild(el('span','text-[10px] text-muted-foreground', hint));
  return wrap;
}

async function trDownload(url, body){
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
                              body: JSON.stringify(body)});
  if(!r.ok){
    let msg = 'HTTP ' + r.status;
    try{ const j = await r.json(); msg = j.error || msg; }catch(e){}
    throw new Error(msg);
  }
  const cd = r.headers.get('Content-Disposition') || '';
  let name = 'export.zip';
  const m = /filename\*=UTF-8''([^;]+)/i.exec(cd);
  if(m){ try{ name = decodeURIComponent(m[1]); }catch(e){} }
  const blob = await r.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(()=> URL.revokeObjectURL(a.href), 5000);
  return {bytes: blob.size, name};
}

const fmtBytes2 = n => n > 1048576 ? (n/1048576).toFixed(1)+' MB'
                    : n > 1024 ? (n/1024).toFixed(0)+' KB' : n + ' B';

async function pageTransfer(qs){
  document.title = '导入导出 · BiliLiveDanmakuRec';
  clear(app);
  TR.picked = new Set();
  TR.units = [];
  const wantLive = qs.get('live') || '';
  const wantCh = qs.get('channel') || '';
  TR.onlyDone = true; TR.q = '';

  const wrap = el('div','flex flex-col gap-4');
  app.appendChild(wrap);

  /* ============ 导出 ============ */
  const ex = trCard('导出', '勾选场次与内容 → 压缩包下载 或 直接写进磁盘目录');
  wrap.appendChild(ex);

  // 主播选择
  const rowCh = el('div','mb-2 flex flex-wrap items-center gap-2 text-xs');
  rowCh.appendChild(el('span','text-muted-foreground','主播'));
  const chSel = el('select','h-7 max-w-[260px] rounded-md border border-border/60 bg-background px-2 text-xs');
  rowCh.appendChild(chSel);
  const chTip = el('span','text-[11px] text-muted-foreground','挑一个主播 → 下面列出它的场次');
  rowCh.appendChild(chTip);
  ex.appendChild(rowCh);

  // 场次列表
  const listBar = el('div','mb-1 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground');
  const btnAll = el('button','rounded border border-border/60 px-2 py-0.5 hover:bg-muted','全选');
  const btnNone = el('button','rounded border border-border/60 px-2 py-0.5 hover:bg-muted','清空');
  const btnInv = el('button','rounded border border-border/60 px-2 py-0.5 hover:bg-muted','反选');
  const qInput = el('input','h-7 w-40 rounded-md border border-border/60 bg-background px-2 text-[11px]');
  qInput.placeholder = '过滤标题…';
  const onlyDone = el('input','size-3.5 accent-[var(--primary)]'); onlyDone.type='checkbox'; onlyDone.checked = true;
  const onlyDoneLb = el('label','flex cursor-pointer items-center gap-1');
  onlyDoneLb.appendChild(onlyDone); onlyDoneLb.appendChild(el('span',null,'只看有数据'));
  const pickedTip = el('span','ml-auto tabular-nums','已选 0 场');
  [btnAll,btnNone,btnInv,qInput,onlyDoneLb,pickedTip].forEach(n=>listBar.appendChild(n));
  ex.appendChild(listBar);

  const list = el('div','max-h-[320px] overflow-auto rounded-lg border border-border/40 bg-background/40');
  ex.appendChild(list);

  // 导出内容
  const optBox = el('div','mt-3 flex flex-col gap-2');
  const partsBox = el('div','flex flex-wrap items-center gap-3');
  partsBox.appendChild(el('span','w-16 shrink-0 text-xs text-muted-foreground','导出内容'));
  const pMeta = {v:true}, pCover = {v:true};
  partsBox.appendChild(trCheck('场次信息.json', true, v=>pMeta.v=v));
  partsBox.appendChild(trCheck('封面', true, v=>pCover.v=v));
  optBox.appendChild(partsBox);

  const fmtsBox = el('div','flex flex-wrap items-center gap-x-3 gap-y-1');
  fmtsBox.appendChild(el('span','w-16 shrink-0 text-xs text-muted-foreground','互动数据'));
  const fmtOn = {};
  TR_FMTS.forEach(([k,label,on])=>{
    fmtOn[k] = on;
    fmtsBox.appendChild(trCheck(label, on, v=>fmtOn[k]=v));
  });
  optBox.appendChild(fmtsBox);

  const contBox = el('div','flex flex-wrap items-center gap-3 text-xs');
  contBox.appendChild(el('span','w-16 shrink-0 text-muted-foreground','形态'));
  const cont = {v:'zip'};
  const mkRadio = (val, label, hint)=>{
    const lb = el('label','flex cursor-pointer items-center gap-1.5');
    const r = el('input','size-3.5 accent-[var(--primary)]');
    r.type='radio'; r.name='trCont'; r.value=val; r.checked = (val==='zip');
    r.onchange = ()=>{ if(r.checked){ cont.v = val; dirRow.classList.toggle('hidden', val!=='folder'); } };
    lb.appendChild(r); lb.appendChild(el('span',null,label));
    if(hint) lb.appendChild(el('span','text-[10px] text-muted-foreground',hint));
    return lb;
  };
  contBox.appendChild(mkRadio('zip','压缩包（浏览器下载）'));
  contBox.appendChild(mkRadio('folder','文件夹（写到本机磁盘）'));
  optBox.appendChild(contBox);

  const dirRow = el('div','hidden flex-wrap items-center gap-2 text-xs');
  dirRow.appendChild(el('span','w-16 shrink-0 text-muted-foreground','目录'));
  const dirInput = el('input','h-7 min-w-[280px] flex-1 rounded-md border border-border/60 bg-background px-2 text-[11px]');
  dirInput.placeholder = '留空 = 默认 <数据目录同级>/导出 ，可写绝对路径';
  dirRow.appendChild(dirInput);
  optBox.appendChild(dirRow);
  ex.appendChild(optBox);

  const actRow = el('div','mt-3 flex flex-wrap items-center gap-2');
  const exBtn = el('button','h-8 rounded-lg bg-primary px-3 text-xs font-medium text-primary-foreground hover:opacity-90','导出选中的场次');
  const exTip = el('span','text-[11px] text-muted-foreground','');
  actRow.appendChild(exBtn); actRow.appendChild(exTip);
  ex.appendChild(actRow);

  function syncPick(){
    pickedTip.textContent = `已选 ${TR.picked.size} 场`;
    exBtn.disabled = TR.picked.size === 0;
    exBtn.classList.toggle('opacity-50', TR.picked.size === 0);
  }

  function drawList(){
    clear(list);
    const q = TR.q.trim().toLowerCase();
    const rows = TR.sessions.filter(s=>{
      if(TR.onlyDone && s.hasData === false) return false;
      if(q && !(s.title||'').toLowerCase().includes(q)) return false;
      return true;
    });
    if(!TR.sessions.length){
      list.appendChild(el('div','p-6 text-center text-xs text-muted-foreground','这个主播没有场次'));
      return;
    }
    if(!rows.length){
      list.appendChild(el('div','p-6 text-center text-xs text-muted-foreground','没有匹配的场次'));
      return;
    }
    rows.slice(0, 600).forEach(s=>{
      const r = el('label','flex cursor-pointer items-center gap-2 border-b border-border/30 px-2 py-1.5 text-xs last:border-0 hover:bg-muted/40');
      const cb = el('input','size-3.5 shrink-0 accent-[var(--primary)]');
      cb.type = 'checkbox';
      cb.checked = TR.picked.has(s.liveId);
      cb.onchange = ()=>{ cb.checked ? TR.picked.add(s.liveId) : TR.picked.delete(s.liveId); syncPick(); };
      r.appendChild(cb);
      r.appendChild(el('span','w-[120px] shrink-0 tabular-nums text-muted-foreground', fmtDT(s.start)));
      r.appendChild(el('span','min-w-0 flex-1 truncate text-foreground/90', s.title || '(无标题)'));
      r.appendChild(el('span','shrink-0 tabular-nums text-muted-foreground', `弹幕 ${fmtN(s.danmakus||0)}`));
      if(s.hasData === false)
        r.appendChild(el('span','badge-nodata-soft shrink-0 rounded px-1 text-[10px] font-medium','无数据'));
      list.appendChild(r);
    });
    if(rows.length > 600)
      list.appendChild(el('div','p-2 text-center text-[11px] text-muted-foreground',
        `只列出前 600 场（共 ${rows.length}），请用过滤或「全选」后再取消`));
  }

  btnAll.onclick = ()=>{ TR.sessions.forEach(s=>{ if(!TR.onlyDone || s.hasData !== false) TR.picked.add(s.liveId); }); drawList(); syncPick(); };
  btnNone.onclick = ()=>{ TR.picked.clear(); drawList(); syncPick(); };
  btnInv.onclick = ()=>{ TR.sessions.forEach(s=>{ if(!TR.onlyDone || s.hasData !== false){
      TR.picked.has(s.liveId) ? TR.picked.delete(s.liveId) : TR.picked.add(s.liveId); } }); drawList(); syncPick(); };
  qInput.oninput = ()=>{ TR.q = qInput.value; drawList(); };
  onlyDone.onchange = ()=>{ TR.onlyDone = onlyDone.checked; drawList(); };

  async function loadSessions(uid){
    TR.uid = uid; TR.picked = new Set(); TR.sessions = [];
    list.appendChild(el('div','p-6 text-center text-xs text-muted-foreground','读取场次…'));
    clear(list);
    try{
      const d = await api('/api/channel/' + uid);
      TR.sessions = d.sessions || [];
      chTip.textContent = `${d.name || ''} · ${TR.sessions.length} 场`;
      drawList(); syncPick();
      if(wantLive && TR.sessions.some(s=>s.liveId === wantLive)){
        TR.picked.add(wantLive); drawList(); syncPick();
      }
    }catch(e){
      clear(list);
      list.appendChild(el('div','p-6 text-center text-xs text-destructive','读取失败：' + (e.message || e)));
    }
  }

  exBtn.onclick = async ()=>{
    if(TR.busy || !TR.picked.size) return;
    const fmts = Object.keys(fmtOn).filter(k=>fmtOn[k]);
    if(!fmts.length && !pMeta.v && !pCover.v){ exTip.textContent = '至少勾一项内容或格式'; return; }
    TR.busy = true; exBtn.disabled = true; exBtn.textContent = '导出中…';
    exTip.textContent = `处理 ${TR.picked.size} 场…`;
    const body = {live_ids:[...TR.picked], parts:[], fmts,
                  container: cont.v, dir: dirInput.value.trim()};
    if(pMeta.v) body.parts.push('meta');
    if(pCover.v) body.parts.push('cover');
    try{
      if(cont.v === 'folder'){
        const r = await api('/api/transfer/export', {method:'POST',
          headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
        TR.lastFolder = r.path || '';
        exTip.textContent = `✓ ${r.files} 个文件 / ${fmtBytes2(r.bytes)} → ${r.path}`;
        const openBtn = el('button','rounded border border-border/60 px-2 py-0.5 text-[11px] hover:bg-muted','打开文件夹');
        openBtn.onclick = ()=> postJSON('/api/reveal', {path: TR.lastFolder});
        actRow.appendChild(openBtn);
      }else{
        const r = await trDownload('/api/transfer/export', body);
        exTip.textContent = `✓ 已下载 ${r.name}（${fmtBytes2(r.bytes)}）`;
      }
    }catch(e){
      exTip.textContent = '✗ ' + (e.message || e);
    }finally{
      TR.busy = false; exBtn.disabled = false; exBtn.textContent = '导出选中的场次'; syncPick();
    }
  };

  /* ============ 导入 ============ */
  const im = trCard('导入', '压缩包 / 单文件 / 整场文件夹都行，先探测再写盘');
  wrap.appendChild(im);

  const drop = el('div','flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border/70 bg-background/40 px-3 py-6 text-center text-xs text-muted-foreground');
  drop.appendChild(el('div','text-foreground/80','把 zip / 数据文件拖到这里'));
  drop.appendChild(el('div','text-[11px]','或 '));
  const btnFiles = el('button','rounded border border-border/60 px-2 py-1 text-[11px] hover:bg-muted','选择文件');
  const btnDir = el('button','rounded border border-border/60 px-2 py-1 text-[11px] hover:bg-muted','选择文件夹');
  const dropBtns = el('div','flex items-center gap-2');
  dropBtns.appendChild(btnFiles); dropBtns.appendChild(el('span','text-[11px]','或')); dropBtns.appendChild(btnDir);
  drop.appendChild(dropBtns);
  drop.appendChild(el('div','text-[10px] text-muted-foreground/80',
    '认：events.parquet / records.extra.jsonl(.gz) / 原始数据.msgpack(.gz) / 互动数据.csv/.xml/.json'));
  drop.appendChild(el('div','text-[10px] text-muted-foreground/80',
    '也认得录播姬目录：<房间号-主播名>/录制-…xml（自动配封面、按时间并段）'));
  drop.appendChild(el('div','text-[10px] text-muted-foreground/80',
    '视频（flv/mp4）和录播姬的 .txt 日志不会上传；整个录制目录建议填上面的「本机路径」'));

  // 选择文件夹后常驻一行：跳过了多少无关文件、要不要改用本机路径
  const skipNote = el('div','mt-2 hidden rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[11px] text-amber-700 dark:text-amber-400','');

  const pathRow = el('div','mt-2 flex flex-wrap items-center gap-2 text-xs');
  pathRow.appendChild(el('span','text-muted-foreground','本机路径（推荐）'));
  const pathInput = el('input','h-7 min-w-[280px] flex-1 rounded-md border border-border/60 bg-background px-2 text-[11px]');
  pathInput.placeholder = 'D:\\下载\\某场.zip 或 D:\\导出\\某主播 （不经过浏览器，最快）';
  const pathBtn = el('button','h-7 rounded-md border border-border/60 px-2 text-[11px] hover:bg-muted','读取');
  pathRow.appendChild(pathInput); pathRow.appendChild(pathBtn);
  im.appendChild(pathRow);
  im.appendChild(drop);
  im.appendChild(skipNote);

  // 一次最多处理多少场：录播姬根目录动辄上千场，预览/导入都得有闸
  const limitRow = el('div','mt-2 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground');
  limitRow.appendChild(el('span', null, '最多场次'));
  const limitInput = el('input','h-7 w-20 rounded-md border border-border/60 bg-background px-2 text-[11px] tabular-nums');
  limitInput.type = 'number'; limitInput.min = '0'; limitInput.value = '100';
  limitRow.appendChild(limitInput);
  limitRow.appendChild(el('span', null, '（0 = 不限；按开播时间取最新的这几场）'));
  im.appendChild(limitRow);

  const imTip = el('div','mt-2 text-[11px] text-muted-foreground','');
  im.appendChild(imTip);

  const unitBox = el('div','mt-2 max-h-[320px] overflow-auto rounded-lg border border-border/40 bg-background/40');
  im.appendChild(unitBox);

  const imAct = el('div','mt-2 flex flex-wrap items-center gap-2');
  const runBtn = el('button','h-8 rounded-lg bg-primary px-3 text-xs font-medium text-primary-foreground hover:opacity-90','开始导入');
  runBtn.disabled = true; runBtn.classList.add('opacity-50');
  const cmpBtn = el('button','h-8 rounded-lg border border-border/60 px-3 text-xs font-medium hover:bg-muted','两源对照');
  cmpBtn.disabled = true; cmpBtn.classList.add('opacity-50');
  cmpBtn.title = '把库里这一场和刚选的 XML 逐条摆开对照（只读，不导入）';
  const imResult = el('div','text-[11px] text-muted-foreground','');
  imAct.appendChild(runBtn); imAct.appendChild(cmpBtn); imAct.appendChild(imResult);
  im.appendChild(imAct);

  // 对照页要「库里那一场」的 live_id：优先用匹配到的已有场次，其次用 XML 算出来的
  // 对照页要「库里那一场」的 live_id：优先用匹配到的已有场次，其次用 XML 算出来的。
  // 交接走 sessionStorage：Windows 路径里的反斜杠塞进 location.hash 会被浏览器改写成 /，
  // 结果 path 变成 D://x//y，服务端就找不到目录了。
  function cmpLiveId(u){
    return (u.existing && u.existing.live_id) || u.liveId || '';
  }
  function openCompare(u){
    const live = cmpLiveId(u);
    if(!live) return;
    const lp = TR.lastPayload || {};
    try{
      sessionStorage.setItem('cmpPend', JSON.stringify({
        live: live, path: normPath(lp.path || ''), token: TR.token || lp.token || '',
        uid: u.uid || 0, start: u.start || 0}));
    }catch(e){}
    location.hash = '#/compare?auto=1';
  }
  let CMP_FIRST = null;
  function syncCmpBtn(){
    const first = (TR.units || []).find(u=>u.ok && cmpLiveId(u));
    cmpBtn.disabled = !first;
    cmpBtn.classList.toggle('opacity-50', !first);
    CMP_FIRST = first || null;
  }
  cmpBtn.onclick = ()=>{
    if(!CMP_FIRST) return;
    if((TR.units || []).filter(u=>u.ok).length > 1)
      imResult.textContent = '对照一次看一场，已打开第一场';
    openCompare(CMP_FIRST);
  };

  function drawUnits(d){
    clear(unitBox);
    TR.units = d.units || [];
    if(!TR.units.length){
      unitBox.appendChild(el('div','p-6 text-center text-xs text-muted-foreground',
        '没识别到可导入的场次：确认选的是整场目录/压缩包，或数据文件本身'));
      runBtn.disabled = true; runBtn.classList.add('opacity-50');
      return;
    }
    TR.units.forEach(u=>{
      const r = el('div','flex flex-wrap items-center gap-2 border-b border-border/30 px-2 py-1.5 text-xs last:border-0');
      if(!u.ok){
        r.appendChild(el('span','shrink-0 rounded bg-destructive/15 px-1 text-[10px] text-destructive','跳过'));
        r.appendChild(el('span','min-w-0 flex-1 truncate text-muted-foreground', u.name));
        r.appendChild(el('span','text-[10px] text-muted-foreground', u.reason || ''));
      }else{
        r.appendChild(el('span', u.action === '合并'
          ? 'shrink-0 rounded bg-amber-500/15 px-1 text-[10px] text-amber-600 dark:text-amber-400'
          : 'shrink-0 rounded bg-emerald-500/15 px-1 text-[10px] text-emerald-600 dark:text-emerald-400', u.action));
        r.appendChild(el('span','w-[110px] shrink-0 tabular-nums text-muted-foreground', fmtDate(u.start)));
        r.appendChild(el('span','min-w-0 flex-1 truncate text-foreground/90', u.title || '(无标题)'));
        const who = u.uName || (u.uid ? `UID ${u.uid}` : (u.roomId ? `房间 ${u.roomId}（UID 待解析）` : '主播未知'));
        const whoEl = el('span','shrink-0 text-[10px] text-muted-foreground', who);
        if(!u.uid && u.roomId) whoEl.title = '导入时会用房间号自动解析主播 UID';
        r.appendChild(whoEl);
        if(u.roomId) r.appendChild(el('span','shrink-0 rounded bg-sky-500/10 px-1 text-[10px] text-sky-600 dark:text-sky-400','房 '+u.roomId));
        r.appendChild(el('span','shrink-0 tabular-nums text-muted-foreground', `${fmtN(u.records)} 条`));
        r.appendChild(el('span','shrink-0 rounded bg-muted px-1 text-[10px] text-muted-foreground', u.srcLabel || u.src || ''));
        if(u.detect && u.detect.kind === 'bililive-recorder'){
          const segs = u.detect.segments || 1;
          const badge = el('span','shrink-0 rounded bg-violet-500/15 px-1 text-[10px] text-violet-600 dark:text-violet-400',
            `录播姬 ${u.detect.roomId}` + (segs > 1 ? ` · ${segs}段` : ''));
          badge.title = `${u.detect.roomDir || ''}｜uid 来源 ${u.detect.uidFrom || '?'}` +
                        (u.detect.videos ? `｜视频 ${u.detect.videos} 个（不导入）` : '');
          r.appendChild(badge);
        }
        const from = u.uidFrom || (u.detect && u.detect.uidFrom) || '';
        if(from){
          const srcTag = el('span','shrink-0 rounded bg-muted px-1 text-[10px] text-muted-foreground','UID: '+from);
          srcTag.title = '主播 UID 的识别来源；B站接口表示本机库里没有，按房间号现查';
          r.appendChild(srcTag);
        }
        if(u.cover) r.appendChild(el('span','shrink-0 text-[10px] text-muted-foreground','含封面'));
        if(cmpLiveId(u)){
          const lnk = el('button','shrink-0 rounded border border-border/60 px-1.5 text-[10px] hover:bg-muted','对照');
          lnk.title = '把库里这场和这份 XML 逐条摆开对照（只读）';
          lnk.onclick = ()=> openCompare(u);
          r.appendChild(lnk);
        }
        if(u.warn && u.warn.length) r.appendChild(el('span','shrink-0 text-[10px] text-amber-600 dark:text-amber-400', u.warn[0]));
      }
      unitBox.appendChild(r);
    });
    const okN = TR.units.filter(u=>u.ok).length;
    runBtn.disabled = okN === 0; runBtn.classList.toggle('opacity-50', okN === 0);
    syncCmpBtn();
    runBtn.textContent = `开始导入（${okN} 场）`;
  }

  async function doProbe(payload, label){
    payload.limit = Number(limitInput.value || 0) || 0;
    imTip.textContent = (label || '') + ' 探测中…';
    clear(unitBox);
    try{
      const d = await api('/api/transfer/import/probe', {method:'POST',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
      TR.probeRoot = d.root || '';
      TR.lastPayload = payload;                 // 对照页要原样带上 token / path
      TR.token = d.token || payload.token || '';
      TR.kind = d.kind || '';
      drawUnits(d);
      const kindTxt = d.kind === 'bililive-recorder' ? '识别为【录播姬】· ' : '';
      imTip.textContent = `${label || ''}${label ? ' · ' : ''}${kindTxt}识别 ${d.ok} 场${d.fail ? `，${d.fail} 个跳过` : ''}` +
                          (d.limit ? `（最多处理 ${d.limit} 场）` : '') +
                          (d.note ? ` · ${d.note}` : '');
    }catch(e){
      imTip.textContent = '✗ ' + (e.message || e);
      runBtn.disabled = true; runBtn.classList.add('opacity-50');
    }
  }

  // 只上传「用得上的」：录播姬目录里成百上千个 .flv/.mp4 传上来毫无意义（几个 GB 起），
  // 服务端只认 xml / 数据文件 / 封面。这里先筛一遍，并告诉用户跳过了多少。
  // .zip 也放行：服务端 ensure_root 会把「只放了一个 zip 的暂存目录」自动摊开
  const TR_NEED = ['.zip', '.xml', '.json', '.jsonl', '.jsonl.gz', '.gz', '.msgpack',
                   '.xz', '.parquet', '.csv'];
  const TR_IMG = ['.jpg', '.jpeg', '.png', '.webp'];
  const TR_VIDEO = ['.flv', '.mp4', '.ts', '.mkv', '.m4a', '.aac', '.m3u8', '.hevc',
                    '.ass', '.srt', '.srt.vtt'];
  function trUsable(f){
    const n = (f.name || '').toLowerCase();
    if (/\.cover\.(jpg|jpeg|png|webp)$/.test(n)) return true;
    if (TR_VIDEO.some(e => n.endsWith(e))) return false;
    if (n.endsWith('.txt') || n.endsWith('.log')) return false;   // 录播姬的「视频问题日志」
    if (TR_NEED.some(e => n.endsWith(e))) return true;
    return TR_IMG.some(e => n.endsWith(e));
  }

  async function uploadFiles(files){
    if(!files || !files.length) return;
    TR.replay = '';
    const all = [...files];
    const usable = all.filter(trUsable);
    const skip = all.filter(f => !trUsable(f));
    // 0 字节文件（录播姬写入失败 / 空占位）不上传 —— 传上去服务端也存不出东西，
    // 以前这里会收到 400「空文件」并把整批上传**中断**（2026-12-08 用户踩到）。
    const empties = usable.filter(f => !f.size);
    const use = usable.filter(f => f.size > 0);
    const skipBytes = skip.reduce((a, f) => a + (f.size || 0), 0);
    const vids = skip.filter(f => TR_VIDEO.some(e => (f.name || '').toLowerCase().endsWith(e))).length;

    if(!use.length){
      imTip.textContent = empties.length
        ? `✗ 选中的 ${all.length} 个文件全是空的（0 字节）或无关文件，没有可导入的数据。`
        : `✗ 选了 ${all.length} 个文件，但没有一个能导入的（都是视频/日志？）。`
          + '整目录请用上面的「本机路径」，服务端直接读盘，不用上传。';
      return;
    }

    // 关于跳过的说明：无关文件（视频/日志）+ 空文件，都要如实告诉人
    const bits = [];
    if(skip.length) bits.push(`${skip.length} 个无关文件（${vids ? `${vids} 个视频，` : ''}共 ${fmtBytes2(skipBytes)}）`);
    if(empties.length) bits.push(`${empties.length} 个空文件（0 字节）`);
    const skipTxt = bits.length ? `，跳过 ${bits.join('、')}` : '';
    if(bits.length){
      skipNote.classList.remove('hidden');
      skipNote.textContent = `已忽略 ${bits.join('、')} —— 只上传 ${use.length} 个 xml/数据/封面。`
        + (skipBytes > 100 * 1024 * 1024 || use.length > 300
            ? ' 目录很大，建议改用上面的「本机路径」，服务端直接读盘、不用上传。'
            : '');
    }else{
      skipNote.classList.add('hidden');
    }

    const token = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random())
      .replace(/[^0-9a-f]/gi, '').slice(0, 24);
    let done = 0, bytes = 0, skippedByServer = 0, failed = 0, firstErr = '';
    for(const f of use){
      const rel = f.webkitRelativePath || f.name;
      done++;
      imTip.textContent = `上传 ${done}/${use.length}：${rel}` + (bits.length ? `（已跳过 ${bits.join('、')}）` : '');
      let r;
      try{
        r = await fetch(`/api/transfer/import/upload?token=${token}&rel=${encodeURIComponent(rel)}`,
                        {method:'POST', body: f});
      }catch(e){
        // 网络层失败（连接被重置、服务端重启）也不要中断整批：记下继续
        failed++; firstErr = firstErr || ('网络错误：' + (e && e.message ? e.message : e));
        continue;
      }
      if(!r.ok){
        if(r.status === 415){ skippedByServer++; continue; }   // 服务端也挡视频/字幕
        let m = 'HTTP ' + r.status;
        try{ m = (await r.json()).error || m; }catch(e){}
        failed++; firstErr = firstErr || m;
        continue;                                             // 继续传下一个，别整批放弃
      }
      let js = {};
      try{ js = await r.json(); }catch(e){}
      if(js && js.skip){ skippedByServer++; continue; }        // 服务端判定跳过（空文件等）
      bytes += f.size;
    }

    const okCount = use.length - skippedByServer - failed;
    if(!okCount){
      imTip.textContent = `✗ 一个都没传上去（${use.length} 个全部失败）` + (firstErr ? `：${firstErr}` : '')
        + '。整目录建议改用上面的「本机路径」。';
      return;
    }
    if(failed){
      imTip.textContent = `⚠ 有 ${failed} 个文件上传失败（${firstErr}），其余已上传，继续识别…`;
      await new Promise(r => setTimeout(r, 600));
    }
    const failTxt = failed ? `，${failed} 个失败` : '';
    const svTxt = skippedByServer ? `，${skippedByServer} 个被服务端跳过` : '';
    await doProbe({token},
      `已上传 ${okCount} 个文件（${fmtBytes2(bytes)}）` + skipTxt + svTxt + failTxt);
  }

  const pickFiles = (dir)=>{
    const inp = document.createElement('input');
    inp.type = 'file'; inp.multiple = true;
    if(dir){ inp.webkitdirectory = true; }
    else { inp.accept = '.zip,.parquet,.jsonl,.gz,.msgpack,.xz,.csv,.xml,.json'; }
    inp.onchange = ()=> uploadFiles(inp.files);
    inp.click();
  };
  btnFiles.onclick = ()=> pickFiles(false);
  btnDir.onclick = ()=> pickFiles(true);
  pathBtn.onclick = ()=>{
    TR.replay = '';                 // 手动填路径时，别再拿一键导入的包
    const p = pathInput.value.trim();
    if(!p){ imTip.textContent = '填一个本机路径'; return; }
    doProbe({path: p}, '本机路径');
  };

  ['dragenter','dragover'].forEach(ev=> drop.addEventListener(ev, e=>{
    e.preventDefault(); drop.classList.add('bg-muted/40');
  }));
  ['dragleave','drop'].forEach(ev=> drop.addEventListener(ev, e=>{
    e.preventDefault(); drop.classList.remove('bg-muted/40');
  }));
  drop.addEventListener('drop', e=>{
    const f = e.dataTransfer && e.dataTransfer.files;
    if(!f || !f.length) return;
    if(f.length === 1 && !/\.[a-z0-9]+$/i.test(f[0].name)){
      imTip.textContent = '拖进来的看起来是文件夹：请用「选择文件夹」，或直接填本机路径';
      return;
    }
    uploadFiles(f);
  });

  runBtn.onclick = async ()=>{
    if(TR.busy) return;
    const payload = TR.token ? {token: TR.token}
                  : (TR.replay ? {replay: TR.replay} : {path: pathInput.value.trim()});
    payload.limit = Number(limitInput.value || 0) || 0;
    TR.busy = true; runBtn.disabled = true; runBtn.textContent = '导入中…';
    imResult.textContent = '写盘 + 登记 state.db + 增量索引…';
    try{
      const d = await api('/api/transfer/import/run', {method:'POST',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
      imResult.textContent = `✓ ${d.ok} 场 / ${fmtN(d.records)} 条（新增 ${fmtN(d.added)} 条）` +
        ` · ${d.ms}ms` + (d.indexing ? ' · 已开始增量索引' : '');
      const bad = (d.results || []).filter(r=>!r.ok);
      if(bad.length){
        clear(unitBox);
        bad.forEach(r=> unitBox.appendChild(el('div','px-2 py-1 text-[11px] text-destructive',
          `✗ ${r.name}：${r.reason || '未知原因'}`)));
      }else{
        clear(unitBox);
        (d.results || []).forEach(r=>{
          const line = el('div','flex flex-wrap items-center gap-2 border-b border-border/30 px-2 py-1.5 text-xs last:border-0',
            `${r.action} · ${r.title || r.name} · ${fmtN(r.records)} 条（新增 ${fmtN(r.added)}）`);
          // 时间轴对齐、匿名副本合并这类提示要看得见，否则「新增 0」会让人以为没导入
          if(r.warn && r.warn.length)
            line.appendChild(el('span','text-[10px] text-amber-600 dark:text-amber-400', r.warn.join('；')));
          unitBox.appendChild(line);
        });
      }
      runBtn.disabled = true; runBtn.classList.add('opacity-50');
      runBtn.textContent = '导入完成';
    }catch(e){
      imResult.textContent = '✗ ' + (e.message || e);
      runBtn.disabled = false;
    }finally{
      TR.busy = false;
      if(runBtn.textContent === '导入中…'){ runBtn.disabled = false; runBtn.textContent = '开始导入'; }
    }
  };

  // 主播下拉：按场次数排序，选中后加载场次
  try{
    const d = await api('/api/channels?size=200&sort=sessions');
    TR.channels = d.items || d.channels || [];
    chSel.appendChild(el('option', null, '— 选择主播 —')).value = '';
    TR.channels.forEach(c=>{
      const o = el('option', null, `${c.name || c.uid}（${fmtN(c.n || c.sessions || 0)} 场）`);
      o.value = c.uid; chSel.appendChild(o);
    });
    chSel.onchange = ()=>{ if(chSel.value) loadSessions(chSel.value); };
    const init = wantCh || (TR.channels.find(c=>String(c.uid) === String(wantCh)) || {}).uid;
    if(wantLive){
      // 从场次页跳过来：直接用这个 liveId 反查主播
      try{
        const s = await api('/api/live/' + encodeURIComponent(wantLive) + '?limit=1');
        const uid = s.meta && (s.meta.channel_uid || s.meta.channelUid);
        if(uid){
          // 下拉只装了前 200 个主播，这个不在里面就临时补一个选项
          if(!TR.channels.some(c=> String(c.uid) === String(uid))){
            const o = el('option', null, `${s.meta.channel_name || uid}（当前场次）`);
            o.value = uid; chSel.appendChild(o);
          }
          chSel.value = String(uid);
          await loadSessions(uid);
        }
      }catch(e){}
    }else if(init){
      chSel.value = String(init); await loadSessions(init);
    }
  }catch(e){
    chTip.textContent = '主播列表读取失败：' + (e.message || e);
  }
  drawList(); syncPick();

  /* ---- 一键导入：从回放补档页带过来的包 ---- */
  const autoPack = qs.get('auto') || '';
  if(autoPack){
    if(!/^replay_\d+_\d{8}-\d{6}\.zip$/.test(autoPack)){
      imTip.textContent = '自动导入参数不合法：' + autoPack;
    }else{
      imTip.textContent = `已带上回放包 ${autoPack}，正在探测…`;
      TR.replay = autoPack;              // 开始导入时按包名走服务端路径，不经过浏览器
      limitInput.value = '0';            // 一整批都导，别被默认的 100 场截断
      await doProbe({replay: autoPack}, '一键导入');
      if(!runBtn.disabled){
        imTip.textContent = '探测完成，开始导入…';
        runBtn.click();
      }
    }
  }
}

/* ---------- 两源对照（导入前核对） ---------- */
const CMP = {d: null, entries: [], pickedA: null, pickedB: null, manual: [], learned: [],
             cap: 2000, filter: 'all'};

function cmpRowCells(r, side, em){
  const td = el('td','px-2 py-1 align-top');
  if(!r){ td.appendChild(el('span','text-muted-foreground/50','—')); return td; }
  // 接口给的是数组：[ts, type, uid, uname, message, count, price, emoji]
  const [ts, type, uid, uname, msg, count, price] = r;
  const t = el('div','text-[10px] tabular-nums text-muted-foreground',
    fmtTime(ts) + (uid ? '  uid ' + uid : '  uid 0'));
  const nm = el('div','truncate text-[11px] font-medium', uname || '(空)');
  td.append(t, nm);
  // 表情行：一条只有「[图床URL]」、另一条只有「[表情名]」，原文都没法读。
  // 后端把两边都折算成了同一张图（em=[名字, 图]），这里直接画图 + 名字。
  if(em && em[1]){
    const line = el('div','flex items-center gap-1');
    const pic = biliImg(em[1], '表情');
    pic.className = 'emj';
    pic.title = em[0] ? ('[' + em[0] + ']') : em[1];
    line.appendChild(pic);
    if(em[0]) line.appendChild(el('span','text-[10px] text-muted-foreground', '[' + em[0] + ']'));
    td.appendChild(line);
  }else{
    td.appendChild(el('div','break-all text-[11px] text-muted-foreground', msg || ''));
  }
  if(type !== 0){
    const tag = {1:'礼物', 2:'舰长', 3:'SC'}[type] || ('类型' + type);
    td.appendChild(el('span','mr-1 rounded bg-muted px-1 text-[10px]',
      tag + ' ×' + count + (price ? '  ¥' + price : '')));
  }
  td.dataset.side = side;
  return td;
}

async function pageCompare(qs){
  document.title = '两源对照 · BiliLiveDanmakuRec';
  clear(app);
  CMP.entries = []; CMP.pickedA = null; CMP.pickedB = null; CMP.manual = []; CMP.d = null;
  CMP.learned = [];

  app.appendChild(el('h1','mb-1 text-base font-semibold','两源对照（导入前核对）'));
  app.appendChild(el('p','mb-3 text-xs text-muted-foreground',
    '选一场 → 填 XML 所在的目录（本机绝对路径，或单个 XML 文件）→ 开始对照。'
    + '左＝库里这一场已有的记录，右＝要导入的 XML（时间轴已按检测到的偏移对齐）。'
    + '绿色＝自动配对，黄色＝礼物数量不一致（取大），红色＝只有一边有。'
    + '表情会按表情库把「[表情名]」和「[图床URL]」认成同一条（现场查不到的会顺手抓一次该直播间面板）。'
    + '点一条只有 A 的行、再点一条只有 B 的行，可以手工配成一对 —— 手工配的会记进表情库，下次自动认得。'));

  const bar = el('div','mb-2 flex flex-wrap items-center gap-2');
  const sel = el('select','h-8 min-w-[300px] rounded-lg border border-border/60 bg-background px-2 text-xs');
  sel.appendChild(el('option', null, '选一场最近改过的…'));
  const liveInp = el('input','h-8 w-[300px] rounded-lg border border-border/60 bg-background px-2 text-xs');
  liveInp.placeholder = 'live_id（UUID）';
  liveInp.value = qs.get('live') || '';
  const pathInp = el('input','h-8 w-[300px] rounded-lg border border-border/60 bg-background px-2 text-xs');
  pathInp.placeholder = '本机路径（XML 文件或目录，绝对路径）';
  pathInp.value = qs.get('path') || '';
  const tokInp = el('input','h-8 w-[220px] rounded-lg border border-border/60 bg-background px-2 text-xs');
  tokInp.placeholder = '或上传 token';
  tokInp.value = qs.get('token') || '';
  // 从「导入」页点「对照」过来：参数放在 sessionStorage（路径里的反斜杠不能进 hash）
  let PEND = null;
  if(qs.get('auto') === '1'){
    try{
      PEND = JSON.parse(sessionStorage.getItem('cmpPend') || 'null');
      sessionStorage.removeItem('cmpPend');
      if(PEND){
        if(PEND.live) liveInp.value = PEND.live;
        if(PEND.path){ pathInp.value = normPath(PEND.path); tokInp.value = ''; }
        else if(PEND.token) tokInp.value = PEND.token;
      }
    }catch(e){}
  }
  const go = el('button','h-8 rounded-lg bg-primary px-3 text-xs font-medium text-primary-foreground hover:opacity-90','开始对照');
  const filt = el('select','h-8 rounded-lg border border-border/60 bg-background px-2 text-xs');
  [['all','全部'],['mask','只看匿名副本'],['solo','只看未配对'],['gift','只看礼物类']].forEach(([v,t])=>{
    const o = el('option', null, t); o.value = v; filt.appendChild(o);
  });
  filt.onchange = ()=>{ CMP.filter = filt.value; draw(); };
  bar.append(sel, liveInp, pathInp, tokInp, go, filt);
  app.appendChild(bar);

  const tip = el('div','mb-2 text-xs text-muted-foreground','');
  const chips = el('div','mb-2 flex flex-wrap items-center gap-2 text-[11px]');
  const wrap = el('div','overflow-auto rounded-xl border border-border/60');
  app.append(tip, chips, wrap);

  try{
    const rec = await api('/api/compare/recent');
    (rec.items || []).forEach(it=>{
      const o = el('option', null, `${(it.at || '').slice(5, 16)} · ${it.title || it.live_id}`);
      o.value = it.live_id;
      sel.appendChild(o);
    });
  }catch(e){ /* 没库也能用 */ }
  sel.onchange = ()=>{ if(sel.value) liveInp.value = sel.value; };

  function chip(text, cls){
    return el('span','rounded px-1.5 py-0.5 ' + (cls || 'bg-muted text-muted-foreground'), text);
  }

  /* 手工配对 → 记进表情库。
     库里可能是 [图床URL]、XML 是 [表情名]，同一个表情两种写法，光看字符串配不上；
     手工配上以后把「名字 ↔ 图」记下来，下次对照和导入都会认成同一条。
     口径：有方括号的（通用/充电/装扮收藏集）是全局；没方括号的（房间专属）只对这场主播生效。 */
  async function learnPair(ia, ib){
    const d = CMP.d;
    if(!d) return;
    try{
      const r = await api('/api/emoji/learn', {method:'POST',
        headers:{'Content-Type':'application/json'},
        body: JSON.stringify({uid: d.emoji_uid || 0,
          pairs: [{a: d.a[ia], b: d.b[ib]}]})});
      const got = (r && r.learned) || [];
      if(!got.length){
        tip.textContent = '这一对没学到表情（要一边是图、一边是名字）';
        return;
      }
      CMP.learned.push(...got);
      // 立刻把学到的图画到这两行上，不用重跑整场对照
      const url = got[0].url, name = got[0].name || '';
      d.a_emoji = d.a_emoji || {}; d.b_emoji = d.b_emoji || {};
      d.a_emoji[ia] = d.a_emoji[ia] || [name, url];
      d.b_emoji[ib] = d.b_emoji[ib] || [name, url];
      tip.textContent = r.note || ('已记入表情库：' + got.length + ' 个');
      draw();
    }catch(e){
      tip.textContent = '表情库写入失败：' + (e.message || e);
    }
  }

  function draw(){
    const d = CMP.d;
    if(!d) return;
    clear(chips);
    // 配对里有多少对是表情（至少有一边被折算成图）
    const emoN = CMP.entries.reduce((n, e)=>{
      if(e.a == null || e.b == null) return n;
      return n + ((((d.a_emoji || {})[e.a] || (d.b_emoji || {})[e.b]) ? 1 : 0));
    }, 0);
    chips.append(
      chip(`偏移 ${d.offset_ms ? (d.offset_ms/1000).toFixed(1) + ' 秒' : '0'}`),
      chip(`库里 ${fmtN(d.a_count)} 行`), chip(`XML ${fmtN(d.b_count)} 行`),
      chip(`配对 ${fmtN(CMP.entries.filter(e=>e.a!=null && e.b!=null && e.kind!=='mask').length)}`,
           'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'),
      chip(`表情 ${fmtN(emoN)}`, 'bg-fuchsia-500/15 text-fuchsia-600 dark:text-fuchsia-400'),
      chip(`匿名副本 ${fmtN(CMP.entries.reduce((n,e)=>n + (e.kind==='mask' ? 1 : 0) + ((e.maskB||[]).length), 0))}`,
           'bg-violet-500/15 text-violet-600 dark:text-violet-400'),
      chip(`仅库里 ${fmtN(CMP.entries.filter(e=>e.b==null).length)}`,
           'bg-sky-500/15 text-sky-600 dark:text-sky-400'),
      chip(`仅 XML ${fmtN(CMP.entries.filter(e=>e.a==null).length)}`,
           'bg-destructive/15 text-destructive'),
      chip(`数量取大 ${fmtN(CMP.entries.filter(e=>e.kind==='max').length)}`,
           'bg-amber-500/15 text-amber-600 dark:text-amber-400'),
      chip(`手工配对 ${CMP.manual.length}`, 'bg-sky-500/15 text-sky-600 dark:text-sky-400'));
    if(d.emoji_fetched)
      chips.append(chip(`现场补表情 ${fmtN(d.emoji_fetched)} 个`,
        'bg-fuchsia-500/15 text-fuchsia-600 dark:text-fuchsia-400'));
    if(CMP.learned.length)
      chips.append(chip(`已记入表情库 ${fmtN(CMP.learned.length)} 个`,
        'bg-fuchsia-500/15 text-fuchsia-600 dark:text-fuchsia-400'));
    if(CMP.manual.length){
      const cp = el('button','rounded border border-border/60 px-1.5 py-0.5 text-[11px] hover:bg-muted','复制手工配对');
      cp.onclick = ()=>{
        navigator.clipboard.writeText(JSON.stringify(CMP.manual, null, 1));
        cp.textContent = '已复制';
      };
      chips.appendChild(cp);
    }

    clear(wrap);
    const tbl = el('table','w-full border-collapse text-left');
    const thead = el('thead');
    const trh = el('tr','bg-muted/40 text-[11px] text-muted-foreground');
    trh.append(el('th','w-[46%] px-2 py-1 font-medium','库里（已有）'),
               el('th','w-[46%] px-2 py-1 font-medium','XML（要导入）'),
               el('th','w-[8%] px-2 py-1 font-medium','判定'));
    thead.appendChild(trh);
    tbl.appendChild(thead);
    const tb = el('tbody');

    const f = CMP.filter || 'all';
    const all = CMP.entries.filter(e=>{
      if(f === 'mask') return e.kind === 'mask';
      if(f === 'solo') return e.a == null || e.b == null;
      if(f === 'gift'){
        const r = e.a != null ? d.a[e.a] : d.b[e.b];
        return r && r[1] !== 0;
      }
      return true;
    });
    const rows = all.slice(0, CMP.cap);
    rows.forEach((e, n)=>{
      const tr = el('tr','border-t border-border/30 align-top');
      const A = e.a == null ? null : d.a[e.a];
      const B = e.b == null ? null : d.b[e.b];
      const tda = cmpRowCells(A, 'a', (d.a_emoji || {})[e.a]);
      const tdb = cmpRowCells(B, 'b', (d.b_emoji || {})[e.b]);
      if(e.maskB && e.maskB.length){
        e.maskB.forEach(j=>{
          const br = d.b[j];
          if(!br) return;
          const box = el('div','mt-1 border-t border-violet-500/30 pt-1');
          box.appendChild(el('div','text-[10px] tabular-nums text-violet-600 dark:text-violet-400',
            fmtTime(br[0]) + '  uid 0'));
          box.appendChild(el('div','truncate text-[11px] font-medium text-violet-600 dark:text-violet-400',
            br[3] || '(空)'));
          box.appendChild(el('div','break-all text-[11px] text-muted-foreground', br[4] || ''));
          tdb.appendChild(box);
        });
      }
      const tdc = el('td','px-2 py-1');
      let label='', cls='text-muted-foreground';
      if(e.a != null && e.b != null){
        if(e.kind === 'manual'){ label='手工'; cls='text-sky-600 dark:text-sky-400'; }
        else if(e.kind === 'max'){ label='取大'; cls='text-amber-600 dark:text-amber-400'; }
        else if(e.kind === 'mask'){ label='匿名副本'; cls='text-violet-600 dark:text-violet-400'; }
        else { label='配对'; cls='text-emerald-600 dark:text-emerald-400'; }
      }else if(e.a == null){ label='仅 XML'; cls='text-destructive'; }
      else { label='仅库里'; cls='text-muted-foreground'; }
      const c = el('span','cursor-pointer ' + cls, label);
      c.title = (e.a != null && e.b != null) ? '点一下拆开（用于手工重配）' : '';
      c.onclick = ()=>{
        if(e.a == null || e.b == null) return;
        const ia = e.a, ib = e.b;                      // 拆开
        const i = CMP.entries.indexOf(e);
        if(i < 0) return;
        CMP.entries.splice(i, 1, {a: ia, b: null, kind: 'a'}, {a: null, b: ib, kind: 'b'});
        CMP.manual = CMP.manual.filter(x=>!(x.a === ia && x.b === ib));
        draw();
      };
      // 整格可点：左列选 A，右列选 B；两边都选好就配成一对
      const pick = (side, idx)=>{
        if(side === 'a'){
          if(idx == null) return;
          if(e.b != null) return;                      // 已配对的行不参与
          CMP.pickedA = (CMP.pickedA === idx ? null : idx);
          if(CMP.pickedA != null) tip.textContent = '已选中左边一条，再点右边一条完成配对';
        }else{
          if(idx == null) return;
          if(e.a != null) return;
          CMP.pickedB = (CMP.pickedB === idx ? null : idx);
          if(CMP.pickedB != null && CMP.pickedA == null)
            tip.textContent = '已选中右边一条，再点左边一条完成配对';
        }
        if(CMP.pickedA != null && CMP.pickedB != null){
          const ia = CMP.pickedA, ib = CMP.pickedB;
          const ea = CMP.entries.findIndex(x=>x.a === ia && x.b == null);
          const eb = CMP.entries.findIndex(x=>x.b === ib && x.a == null);
          if(ea >= 0 && eb >= 0){
            const hi = Math.max(ea, eb), lo = Math.min(ea, eb);
            CMP.entries.splice(hi, 1);
            CMP.entries[lo] = {a: ia, b: ib, kind: 'manual'};
            CMP.manual.push({a: ia, b: ib, a_row: CMP.d.a[ia], b_row: CMP.d.b[ib]});
            tip.textContent = '已手工配对 ' + CMP.manual.length + ' 对';
            learnPair(ia, ib);       // 顺手把「表情名 ↔ 图」记进表情库
          }
          CMP.pickedA = CMP.pickedB = null;
        }
        draw();
      };
      tda.onclick = ()=> pick('a', e.a);
      tdb.onclick = ()=> pick('b', e.b);
      if(e.a != null && CMP.pickedA === e.a) tda.classList.add('bg-primary/10');
      if(e.b != null && CMP.pickedB === e.b) tdb.classList.add('bg-primary/10');
      tda.classList.add('cursor-pointer');
      tdb.classList.add('cursor-pointer');
      tdc.appendChild(c);
      tr.append(tda, tdb, tdc);
      tb.appendChild(tr);
    });
    tbl.appendChild(tb);
    wrap.appendChild(tbl);
    if(all.length > CMP.cap)
      wrap.appendChild(el('div','px-2 py-1 text-[11px] text-muted-foreground',
        `当前筛选 ${fmtN(all.length)} 条，只显示前 ${CMP.cap} 条。`));
  }

  async function run(){
    const live = (liveInp.value || '').trim();
    const path = normPath(pathInp.value || '');
    const token = (tokInp.value || '').trim();
    if(!live){ tip.textContent = '先选一场或填 live_id'; return; }
    if(!path && !token){
      tip.textContent = '还要给「要导入的数据」：填本机路径（XML 文件/目录），或先在导入页上传拿 token';
      return;
    }
    tip.textContent = '读取中…';
    let d;
    try{
      d = await api('/api/compare/run', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({live_id: live, token: token, path: path,
          uid: PEND ? (PEND.uid || 0) : 0, start: PEND ? (PEND.start || 0) : 0})});
    }catch(e){ tip.textContent = '✗ ' + e.message; return; }
    CMP.d = d; CMP.pickedA = CMP.pickedB = null; CMP.manual = [];
    // 配对在前，然后「仅 A」「仅 B」
    let pairs = d.pairs.map(p=>({a:p[0], b:p[1], kind:p[2]}));
    // 同一条实名既配到了实名行、又被匿名行指过来时，别让它在表里出现两次：
    // 把匿名那行挂到已配对的那一行上（B 格里多一行小字），只保留一条主行。
    const hosts = new Map();
    pairs.forEach(e=>{ if(e.b != null && e.kind !== 'mask') hosts.set(e.a, e); });
    pairs = pairs.filter(e=>{
      if(e.kind === 'mask' && hosts.has(e.a)){
        const h = hosts.get(e.a);
        (h.maskB = h.maskB || []).push(e.b);
        return false;
      }
      return true;
    });
    const onlyA = d.only_a.map(i=>({a:i, b:null, kind:'a'}));
    const onlyB = d.only_b.map(j=>({a:null, b:j, kind:'b'}));
    // 按时间排序，读起来像时间轴
    const t = (e)=>{
      const r = e.a != null ? d.a[e.a] : d.b[e.b];
      return r ? r[0] : 0;
    };
    CMP.entries = pairs.concat(onlyA, onlyB).sort((x,y)=>t(x)-t(y));
    tip.textContent = `${d.channel || ''} · ${d.title || ''}｜对照完成`;
    draw();
  }

  go.onclick = run;
  if(liveInp.value) run();
}

/* ---------- 直播回放补档 ----------
   输入主播 → 拉空间「系列」里的直播回放（不在投稿列表，搜索也搜不到）
   → 回放弹幕的 crc32 反查 uid（字典只用本站归档观众）+ 场次真实开播时间
   → 生成 v3 格式 XML，打包下载后丢给「导入导出」即可进库。 */
async function rpJSON(url, opt){
  const r = await fetch(url, opt);
  let j = null;
  try{ j = await r.json(); }catch(e){}
  if(!r.ok || !j || j.ok === false){
    throw new Error((j && j.error) || ('HTTP ' + r.status));
  }
  return j;
}

const rpLocal = sec => {
  if(!sec) return '';
  const d = new Date(sec * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}T` +
         `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
};
const rpEpoch = v => v ? Math.floor(new Date(v).getTime() / 1000) : 0;

function rpState(v){
  if(!v.matched) return {k:'new', label:'未归档', cls:'text-muted-foreground',
                         tip:'库里没有这场，开播时间按标题整点估算，可以手改'};
  if(v.match_status === 'done' && v.match_dir)
    return {k:'done', label:'已归档', cls:'text-primary',
            tip:'库里有这场、目录里也有数据，时间可精确对回原始毫秒'};
  return {k:'meta', label:'有记录·无数据', cls:'text-[var(--chart-3)]',
          tip:`库里有这场（${v.match_status || '无状态'}），开播时间是录制端记的真值，` +
              (v.match_dir ? '但目录里没有原始弹幕' : '但这场没有目录') +
              ' — 导入属于补数据'};
}

/* 回放补档页的「上次工作状态」：切去主页再回来、或刷新，都接着显示。
   - 输入的主播、展开的回放列表、筛选/勾选、开播时间手改、生成结果、正在跑的任务都存一份
   - 任务还在跑时，页面重进后照样接着轮询进度（build 在服务端后台线程里，不会因为离开页面停掉）
   存 localStorage 而不是内存，刷新页面也不丢。 */
const REPLAY_STATE = { uid: '', mode: 'all', picked: [], starts: {}, result: null,
                       job: null, jobUid: 0, jobTotal: 0, doneN: 0, cur: '',
                       info: null, replays: [] };
let REPLAY_TIMER = null;
const REPLAY_STATE_KEY = 'dk-replay-state';
function loadReplayState(){
  try{ const raw = localStorage.getItem(REPLAY_STATE_KEY); if(raw){ Object.assign(REPLAY_STATE, JSON.parse(raw) || {}); } }catch(e){}
}
function saveReplayState(){
  try{ localStorage.setItem(REPLAY_STATE_KEY, JSON.stringify(REPLAY_STATE)); }catch(e){}
}

async function pageReplay(qs){
  document.title = '回放补档 · BiliLiveDanmakuRec';
  clear(app);
  const wrap = el('div','flex flex-col gap-4');
  app.appendChild(wrap);

  let info = null, replays = [], mode = 'all', busy = false, buildBusy = false;
  loadReplayState();
  // 页面状态恢复：上次选的模式、勾选、手改的开播时间、生成结果、正在跑的任务
  const picked0 = new Set();
  try{
    const st = REPLAY_STATE;
    mode = st.mode || 'all';
    for(const bv of (st.picked || [])) picked0.add(bv);
  }catch(e){}

  /* ---- 搜索 ---- */
  const c1 = trCard('直播回放补档',
    '输入主播 uid 或名字 → 拉出空间「系列」里的全部直播回放 → 生成可导入的 XML');
  wrap.appendChild(c1);

  const row1 = el('div','flex flex-wrap items-center gap-2');
  const acBox = el('div','relative');
  const inp = el('input','h-8 w-[320px] rounded-md border border-border/60 bg-background px-2 text-xs');
  inp.placeholder = '主播名 / uid / 房间号';
  inp.autocomplete = 'off';
  if(REPLAY_STATE.uid) inp.value = REPLAY_STATE.uid;     // 预填上次输入的主播
  acBox.appendChild(inp);
  const sug = el('div','absolute left-0 top-full z-30 mt-1 hidden max-h-64 w-[340px] overflow-auto ' +
                    'rounded-lg border border-border/60 bg-card p-1 shadow-lg');
  acBox.appendChild(sug);
  row1.appendChild(acBox);

  const goBtn = el('button','h-8 rounded-lg bg-primary px-3 text-xs font-medium ' +
                           'text-primary-foreground hover:opacity-90','展开回放');
  row1.appendChild(goBtn);
  const tip = el('span','text-[11px] text-muted-foreground','');
  row1.appendChild(tip);
  c1.appendChild(row1);

  const note = el('div','mt-2 text-[11px] leading-relaxed text-muted-foreground');
  note.innerHTML = '字典只用<b>本站归档观众</b>做 crc32 反查，不依赖粉丝牌库；' +
    '查不到的人写 <span class="tabular-nums">uid=0</span>，名字留成 crc 码，等名单更新后可以再回填。' +
    '<br>回放弹幕池只保留尾部（每分P 约 9600 条），所以补进来的条数通常少于原场。';
  c1.appendChild(note);

  let sugTimer = null;
  inp.oninput = ()=>{
    const q = inp.value.trim();
    clearTimeout(sugTimer);
    if(!q || /^\d+$/.test(q)){ sug.classList.add('hidden'); return; }
    sugTimer = setTimeout(async ()=>{
      try{
        const r = await rpJSON('/api/replay/search?q=' + encodeURIComponent(q));
        clear(sug);
        (r.items || []).slice(0, 8).forEach(it=>{
          const b = el('button','flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-xs hover:bg-muted');
          b.appendChild(el('span','flex-1 truncate', it.name || ('uid ' + it.uid)));
          b.appendChild(el('span','shrink-0 text-[10px] tabular-nums text-muted-foreground',
            it.uid + ' · ' + (it.sessions || 0) + ' 场'));
          b.onclick = ()=>{ inp.value = String(it.uid); sug.classList.add('hidden'); run(it.uid); };
          sug.appendChild(b);
        });
        sug.classList.toggle('hidden', !sug.firstChild);
      }catch(e){ sug.classList.add('hidden'); }
    }, 220);
  };
  inp.onkeydown = e=>{ if(e.key === 'Enter'){ sug.classList.add('hidden'); run(inp.value.trim()); } };
  inp.onchange = ()=>{ const v = inp.value.trim(); if(v && v !== REPLAY_STATE.uid){ REPLAY_STATE.uid = v; saveReplayState(); } };
  document.addEventListener('click', e=>{
    // 离开这个页面后节点已脱离 DOM，旧监听器自然失效
    if(!sug.isConnected) return;
    if(!acBox.contains(e.target)) sug.classList.add('hidden');
  });
  goBtn.onclick = ()=> run(inp.value.trim());

  /* ---- 列表 ---- */
  const c2 = trCard('回放列表', '勾选 → 生成 XML');
  c2.classList.add('hidden');
  wrap.appendChild(c2);

  const bar = el('div','mb-2 flex flex-wrap items-center gap-2');
  const cnt = el('span','text-xs tabular-nums','');
  bar.appendChild(cnt);
  let segBox = null;
  bar.appendChild(el('span','ml-1 text-[11px] text-muted-foreground','筛选'));
  const btnAll = el('button','rounded border border-border/60 px-2 py-0.5 text-[11px] hover:bg-muted','全选当前');
  const btnNone = el('button','rounded border border-border/60 px-2 py-0.5 text-[11px] hover:bg-muted','清空');
  bar.appendChild(btnAll); bar.appendChild(btnNone);
  const pickedTip = el('span','ml-auto text-[11px] tabular-nums text-muted-foreground','已选 0 场');
  bar.appendChild(pickedTip);
  c2.appendChild(bar);

  const segWrap = el('div','mb-2');
  c2.appendChild(segWrap);

  const tblBox = el('div','max-h-[440px] overflow-auto rounded-lg border border-border/40');
  const table = el('table','w-full border-collapse text-xs');
  const thead = el('thead');
  const htr = el('tr','bg-muted/40 text-left');
  [['', '34px'], ['日期', '76px'], ['标题', ''], ['时长', '64px'],
   ['开播时间', '206px'], ['状态', '104px']].forEach(([t, w])=>{
    const th = el('th','sticky top-0 z-10 bg-muted/80 px-2 py-1.5 font-medium text-muted-foreground', t);
    if(w) th.style.width = w;
    htr.appendChild(th);
  });
  thead.appendChild(htr);
  table.appendChild(thead);
  const tbody = el('tbody');
  table.appendChild(tbody);
  tblBox.appendChild(table);
  c2.appendChild(tblBox);

  /* ---- 生成 ---- */
  const actRow = el('div','mt-3 flex flex-wrap items-center gap-2');
  const buildBtn = el('button','h-8 rounded-lg bg-primary px-3 text-xs font-medium ' +
                              'text-primary-foreground hover:opacity-90','生成 XML');
  const actTip = el('span','text-[11px] text-muted-foreground','');
  actRow.appendChild(buildBtn); actRow.appendChild(actTip);
  c2.appendChild(actRow);

  // 生成结果卡：标题由 drawResult 自己画，这里只给一个空卡片容器
  const resultBox = el('section','rounded-xl border border-border/60 bg-card/30 p-3 sm:p-4');
  resultBox.classList.add('hidden');
  wrap.appendChild(resultBox);

  /* ---- crc32 回填 ---- */
  const c4 = trCard('crc32 回填',
    '生成时查不到的人会写成 uid=0、名字留成「UID=xxxxxxxx（crc码）」；' +
    '等归档观众变多，用这里按 crc 码反查回真实 uid');
  c4.classList.add('hidden');
  wrap.appendChild(c4);

  const fixBar = el('div','mb-2 flex flex-wrap items-center gap-2');
  const fixBtn = el('button','h-8 rounded-lg bg-primary px-3 text-xs font-medium ' +
                           'text-primary-foreground hover:opacity-90','扫描 crc 占位');
  const fixTip = el('span','text-[11px] text-muted-foreground','');
  fixBar.appendChild(fixBtn); fixBar.appendChild(fixTip);
  c4.appendChild(fixBar);
  fixBtn.onclick = ()=> doFixScan();

  const fixBox = el('div','mt-2');
  c4.appendChild(fixBox);

  const fixPicked = new Set();
  let fixRows = [], fixInfo = null;

  async function doFixScan(){
    if(!info) return;
    fixBtn.disabled = true;
    const old = fixBtn.textContent;
    fixBtn.textContent = '扫描中…';
    fixTip.textContent = '逐场扫 records，场次多要十几秒';
    clear(fixBox);
    try{
      const r = await rpJSON('/api/replay/fixscan', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({uid: info.uid})
      });
      fixInfo = r;
      fixRows = r.sessions || [];
      fixPicked.clear();
      fixRows.forEach(x=>{ if(x.fix > 0) fixPicked.add(x.folder); });
      fixTip.textContent = `扫了 ${r.scanned} 场 · 字典 ${fmtN(r.dict_size)} 人`;
      drawFix();
    }catch(e){
      fixTip.textContent = '';
      const box = el('div','rounded-lg border border-[var(--destructive)]/40 bg-[var(--destructive)]/10 px-3 py-2 text-[11px]');
      box.textContent = '扫描失败：' + e.message;
      fixBox.appendChild(box);
    }finally{
      fixBtn.disabled = false;
      fixBtn.textContent = old;
    }
  }

  function drawFix(){
    clear(fixBox);
    if(!fixRows.length){
      fixBox.appendChild(el('div','py-4 text-center text-[11px] text-muted-foreground',
        '这个主播没有 uid=0 的 crc 占位弹幕，不用回填。'));
      return;
    }
    const kpi = el('div','mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4');
    [[fmtN(fixInfo.mark), 'crc 占位弹幕'], [fmtN(fixInfo.fix), '当前字典可补回'],
     [String(fixRows.length), '涉及场次'], [fmtN(fixInfo.dict_size), '字典人数']]
      .forEach(([v, k])=>{
        const b = el('div','rounded-lg border border-border/40 bg-background/40 px-2 py-1.5');
        b.appendChild(el('div','text-sm font-semibold tabular-nums text-foreground', v));
        b.appendChild(el('div','text-[10px] text-muted-foreground', k));
        kpi.appendChild(b);
      });
    fixBox.appendChild(kpi);

    if(fixInfo.fix === 0 && fixInfo.mark > 0){
      const w = el('div','mb-3 rounded-lg border border-[var(--chart-3)]/40 bg-[var(--chart-3)]/10 px-3 py-2 text-[11px] leading-relaxed');
      w.textContent = `这 ${fmtN(fixInfo.mark)} 条占位码用当前字典一条也反查不到。` +
        '实测这些码不是发送者 uid 的 crc32（同一句话既能对上真 uid、又对不上码，且多个不同的人共用同一个码），' +
        '多半是早期导入时写坏的，改字典也补不回来；只能重新拉一遍回放、按文本重新对齐。';
      fixBox.appendChild(w);
    }

    const bar2 = el('div','mb-2 flex flex-wrap items-center gap-2');
    const all = el('button','rounded border border-border/60 px-2 py-0.5 text-[11px] hover:bg-muted','全选');
    const none = el('button','rounded border border-border/60 px-2 py-0.5 text-[11px] hover:bg-muted','清空');
    const pickTip = el('span','ml-auto text-[11px] tabular-nums text-muted-foreground','');
    const applyBtn = el('button','h-7 rounded-lg bg-primary px-3 text-[11px] font-medium ' +
                                'text-primary-foreground hover:opacity-90','回填选中');
    bar2.appendChild(all); bar2.appendChild(none); bar2.appendChild(pickTip); bar2.appendChild(applyBtn);
    fixBox.appendChild(bar2);

    const list = el('div','max-h-[320px] overflow-auto rounded-lg border border-border/40');
    const t = el('table','w-full border-collapse text-[11px]');
    const htr = el('tr','bg-muted/40 text-left');
    [['', '34px'], ['日期', '110px'], ['标题', ''], ['crc 占位', '78px'], ['可回填', '78px']]
      .forEach(([x, w])=>{
        const th = el('th','sticky top-0 z-10 bg-muted/80 px-2 py-1.5 font-medium text-muted-foreground', x);
        if(w) th.style.width = w;
        htr.appendChild(th);
      });
    const thead = el('thead'); thead.appendChild(htr); t.appendChild(thead);
    const tb = el('tbody');
    t.appendChild(tb); list.appendChild(t); fixBox.appendChild(list);

    const paint = ()=>{
      pickTip.textContent = `已选 ${fixPicked.size} 场`;
      applyBtn.disabled = fixPicked.size === 0;
      applyBtn.classList.toggle('opacity-50', applyBtn.disabled);
    };

    fixRows.forEach(x=>{
      const tr = el('tr','border-b border-border/30 last:border-0 hover:bg-muted/30');
      const tdCk = el('td','px-2 py-1.5');
      const ck = el('input','size-3.5 accent-[var(--primary)]');
      ck.type = 'checkbox';
      ck.checked = fixPicked.has(x.folder);
      ck.disabled = x.fix === 0;
      ck.onchange = ()=>{ ck.checked ? fixPicked.add(x.folder) : fixPicked.delete(x.folder); paint(); };
      tdCk.appendChild(ck);
      tr.appendChild(tdCk);
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums text-muted-foreground',
        x.start ? fmtDT(x.start * 1000).slice(0, 16) : ''));
      const tdT = el('td','px-2 py-1.5');
      const tt = el('div','truncate', x.title || x.folder);
      tt.title = x.folder;
      tt.style.maxWidth = '440px';
      tdT.appendChild(tt);
      tr.appendChild(tdT);
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums', fmtN(x.mark)));
      const tdF = el('td','px-2 py-1.5 tabular-nums');
      tdF.appendChild(el('span', x.fix ? 'text-primary' : 'text-muted-foreground', fmtN(x.fix)));
      tr.appendChild(tdF);
      tb.appendChild(tr);
    });

    all.onclick = ()=>{ fixRows.forEach(x=>{ if(x.fix > 0) fixPicked.add(x.folder); }); drawFix(); };
    none.onclick = ()=>{ fixPicked.clear(); drawFix(); };
    applyBtn.onclick = ()=> doFixApply(applyBtn, pickTip);
    paint();
  }

  async function doFixApply(btn, pickTip){
    if(!fixPicked.size) return;
    const targets = fixRows.filter(x=>fixPicked.has(x.folder) && x.fix > 0).map(x=>x.folder);
    if(!targets.length) return;
    const willFix = fixRows.filter(x=>fixPicked.has(x.folder))
                           .reduce((s, x)=>s + x.fix, 0);
    if(!confirm(`回填 ${targets.length} 场、共 ${fmtN(willFix)} 条弹幕？\n` +
                '每场都会整场重写（records + parquet），不可撤销。')) return;
    btn.disabled = true;
    const old = btn.textContent;
    let done = 0, fixedAll = 0, failed = [];
    const CH = 12;
    try{
      for(let i = 0; i < targets.length; i += CH){
        const slice = targets.slice(i, i + CH);
        btn.textContent = `回填中 ${done}/${targets.length}`;
        pickTip.textContent = `已回填 ${done} 场 · ${fmtN(fixedAll)} 条`;
        const r = await rpJSON('/api/replay/fixapply', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({uid: info.uid, folders: slice})
        });
        done += r.done || slice.length;
        fixedAll += r.fixed || 0;
        (r.items || []).forEach(it=>{ if(!it.ok) failed.push(it.folder + '：' + it.note); });
      }
      pickTip.textContent = `已回填 ${done} 场 · ${fmtN(fixedAll)} 条`;
      fixTip.textContent = '回填完成' + (failed.length ? `，${failed.length} 场失败` : '') +
        ' · 索引已后台重建，刷新即可看到新 uid';
      if(failed.length) alert('以下场次失败：\n' + failed.slice(0, 6).join('\n'));
      await doFixScan();
    }catch(e){
      pickTip.textContent = '回填中断：' + e.message;
    }finally{
      btn.disabled = false;
      btn.textContent = old;
    }
  }


  const picked = picked0;
  const byBv = {};
  const rowOf = {};

  function counts(){
    let done = 0, meta = 0, fresh = 0;
    replays.forEach(v=>{
      const k = rpState(v).k;
      if(k === 'done') done++; else if(k === 'meta') meta++; else fresh++;
    });
    return {done, meta, fresh, total: replays.length};
  }

  function paintCounts(){
    const c = counts();
    cnt.textContent = `共 ${c.total} 条：已归档 ${c.done} · 有记录无数据 ${c.meta} · 未归档 ${c.fresh}`;
    pickedTip.textContent = `已选 ${picked.size} 场`;
    buildBtn.disabled = picked.size === 0;
    buildBtn.classList.toggle('opacity-50', picked.size === 0);
  }

  function draw(){
    clear(tbody);
    const c = counts();
    const rows = replays.filter(v=>{
      const k = rpState(v).k;
      if(mode === 'all') return true;
      return k === mode;
    });
    if(!rows.length){
      const tr = el('tr');
      const td = el('td','px-2 py-8 text-center text-xs text-muted-foreground','这一档没有回放');
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    rows.forEach(v=>{
      const st = rpState(v);
      const tr = el('tr','border-b border-border/30 last:border-0 hover:bg-muted/30');
      tr.dataset.bv = v.bvid;

      const tdCk = el('td','px-2 py-1.5');
      const ck = el('input','size-3.5 accent-[var(--primary)]');
      ck.type = 'checkbox';
      ck.checked = picked.has(v.bvid);
      ck.onchange = ()=>{ ck.checked ? picked.add(v.bvid) : picked.delete(v.bvid); paintCounts(); saveState(); };
      tdCk.appendChild(ck);
      tr.appendChild(tdCk);

      const d = v.pubdate ? new Date(v.pubdate * 1000) : null;
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums text-muted-foreground',
        d ? `${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}` : ''));

      const tdT = el('td','px-2 py-1.5');
      const ttl = el('div','truncate', v.title);
      ttl.title = v.title;
      ttl.style.maxWidth = '520px';
      tdT.appendChild(ttl);
      tr.appendChild(tdT);

      const mm = Math.round((v.duration || 0) / 60);
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums text-muted-foreground',
        mm >= 60 ? `${Math.floor(mm/60)}:${String(mm%60).padStart(2,'0')}` : `${mm}分`));

      const tdS = el('td','px-2 py-1.5');
      const stInp = el('input','h-6 w-[190px] rounded border border-border/60 bg-background px-1 text-[11px]');
      stInp.type = 'datetime-local';
      stInp.step = '1';
      stInp.value = v.suggest_start ? rpLocal(v.suggest_start) : '';
      stInp.title = v.matched ? '开播时间来自场次记录（精确到秒）' : '标题整点估算，可以手改';
      stInp.onchange = ()=> saveState();
      tdS.appendChild(stInp);
      tr.appendChild(tdS);

      const tdTag = el('td','px-2 py-1.5');
      const tag = el('span', 'text-[11px] ' + st.cls, st.label);
      tag.title = st.tip;
      tdTag.appendChild(tag);
      tr.appendChild(tdTag);

      rowOf[v.bvid] = {tr, ck, stInp};
      tbody.appendChild(tr);
    });
    paintCounts();
  }

  // 把上次手改过的开播时间写回输入框（只在展开/恢复时调，别在每次重绘时覆盖用户输入）
  function applyRestoredStarts(){
    const starts = REPLAY_STATE.starts || {};
    for(const bv in rowOf){
      const v = replays.find(x=>x.bvid === bv);
      if(v && starts[bv] && rowOf[bv] && rowOf[bv].stInp){
        rowOf[bv].stInp.value = starts[bv];
      }
    }
  }

  function pickMode(){
    picked.clear();
    replays.forEach(v=>{
      const k = rpState(v).k;
      if(mode !== 'all' && k !== mode) return;
      if(v.suggest_start) picked.add(v.bvid);
    });
    draw();
    saveState();
  }

  // 把当前页面的「工作状态」写进 localStorage：切走再回来/刷新都能恢复
  function saveState(){
    REPLAY_STATE.uid = info ? String(info.uid) : (inp.value || '');
    REPLAY_STATE.mode = mode;
    REPLAY_STATE.picked = [...picked];
    const starts = {};
    for(const bv in rowOf){
      const el0 = rowOf[bv] && rowOf[bv].stInp;
      if(el0 && el0.value) starts[bv] = el0.value;
    }
    REPLAY_STATE.starts = starts;
    REPLAY_STATE.replays = replays;
    REPLAY_STATE.info = info;
    saveReplayState();
  }

  btnAll.onclick = ()=> pickMode();
  btnNone.onclick = ()=>{ picked.clear(); draw(); };

  async function run(spec){
    if(busy) return;
    if(!spec){ tip.textContent = '先填 uid 或主播名'; return; }
    busy = true;
    c2.classList.add('hidden');
    resultBox.classList.add('hidden');
    tip.textContent = '正在拉回放列表…（空间系列里翻页，243 条大约几秒）';
    try{
      const r = await rpJSON('/api/replay/info?uid=' + encodeURIComponent(spec));
      info = r.info;
      replays = r.replays || [];
      tip.textContent = `${info.name || ('uid ' + info.uid)} · 房间 ${info.room_id || '?'} · ` +
                        `回放 ${replays.length} 条 · 库里 ${r.sessions} 场有记录`;
      c2.classList.remove('hidden');
      c4.classList.remove('hidden');
      fixTip.textContent = '';
      clear(fixBox);
      fixRows = []; fixInfo = null; fixPicked.clear();
      segWrap.innerHTML = '';
      segWrap.appendChild(seg([['all','全部'], ['done','已归档'], ['meta','有记录·无数据'],
                               ['new','未归档']], mode, v=>{ mode = v; draw(); saveState(); }));
      // 默认勾「还需要补的」：库里没这场 / 库里有记录但没数据；已归档的不用再导
      picked.clear();
      replays.forEach(v=>{
        const k = rpState(v).k;
        if(k !== 'done' && v.suggest_start) picked.add(v.bvid);
      });
      // 同一主播上次手动改过的勾选 / 开播时间，继续沿用
      if(REPLAY_STATE.uid && String(REPLAY_STATE.uid) === String(info.uid)){
        const pv = REPLAY_STATE.picked || [];
        if(pv.length) { picked.clear(); pv.forEach(bv=>picked.add(bv)); }
      }
      draw();
      if(String(REPLAY_STATE.uid) === String(info.uid)) applyRestoredStarts();
      saveState();
    }catch(e){
      tip.textContent = '';
      c2.classList.add('hidden');
      const box = el('div','mt-2 rounded-lg border border-[var(--destructive)]/40 bg-[var(--destructive)]/10 px-3 py-2 text-[11px]');
      box.textContent = '展开失败：' + e.message;
      c1.appendChild(box);
    }finally{
      busy = false;
    }
  }

  buildBtn.onclick = async ()=>{
    if(!info || !picked.size) return;
    // 上次的任务如果已经结束（st.job 已清空），别拿旧 job 当「进行中」
    const items = [];
    picked.forEach(bv=>{
      const v = replays.find(x=>x.bvid === bv);
      if(!v) return;
      const rec = rowOf[bv];
      const start = rpEpoch(rec && rec.stInp.value) || v.suggest_start || 0;
      if(!start) return;
      items.push({bvid: v.bvid, title: v.title, start});
    });
    if(!items.length) return;
    if(buildBusy) return;                    // 防重复点击：正在跑就不让再起一份
    buildBusy = true;
    if(REPLAY_TIMER){ clearInterval(REPLAY_TIMER); REPLAY_TIMER = null; }
    buildBtn.disabled = true;
    const old = buildBtn.textContent;
    buildBtn.textContent = '生成中…';
    let timer = null;
    const showProg = j=>{
      const n = j.total || items.length, d = j.done_n || 0;
      const pct = n ? Math.round(d * 100 / Math.max(n, 1)) : 0;
      actTip.textContent = j.done ? '' : (`生成中 ${d}/${n}（${pct}%）` +
        (j.current ? ' · ' + j.current : '') + ' — 别重复点，多点会起第二份任务');
      // 同步到状态缓存：离开页面（轮询停掉）再回来时，进度从这里接着显示
      if(!j.done && REPLAY_STATE.job){
        REPLAY_STATE.jobTotal = n;
        REPLAY_STATE.doneN = d; REPLAY_STATE.cur = j.current || '';
        saveReplayState();
      }
    };
    const stop = ()=>{
      if(timer){ clearInterval(timer); timer = null; }
      if(REPLAY_TIMER){ clearInterval(REPLAY_TIMER); REPLAY_TIMER = null; }
      buildBusy = false;
      buildBtn.textContent = old;
      paintCounts();
      buildBtn.disabled = picked.size === 0;
      buildBtn.classList.toggle('opacity-50', picked.size === 0);
    };
    try{
      const r = await rpJSON('/api/replay/build', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({uid: info.uid, room_id: info.room_id, items})
      });
      if(!r.job){ stop(); actTip.textContent = '生成失败：没有返回任务号'; return; }
      REPLAY_STATE.job = r.job; REPLAY_STATE.jobTotal = r.total || items.length;
      REPLAY_STATE.jobUid = info.uid;
      saveReplayState();
      if(r.already) actTip.textContent = r.note || '已有任务在跑，等它完成…';
      await new Promise((resolve, reject)=>{
        const poll = async ()=>{
          try{
            const j = await rpJSON('/api/replay/job?id=' + encodeURIComponent(r.job));
            showProg(j);
            if(!j.done){
              REPLAY_STATE.job = r.job; REPLAY_STATE.jobTotal = j.total || REPLAY_STATE.jobTotal;
              REPLAY_STATE.cur = j.current || ''; REPLAY_STATE.doneN = j.done_n || 0;
              saveReplayState();
            }
            if(j.done){
              clearInterval(timer); timer = null;
              if(j.ok === false || (j.result && j.result.ok === false)){
                reject(new Error(j.error || (j.result && j.result.error) || '生成失败'));
              }else{
                resolve(j.result);
              }
            }
          }catch(e){ clearInterval(timer); reject(e); }
        };
        timer = setInterval(poll, 1500);
        poll();
      }).then(res=>{
        drawResult(res);
        REPLAY_STATE.result = res;
        REPLAY_STATE.job = null; REPLAY_STATE.doneN = 0; REPLAY_STATE.cur = '';
        saveState();
        actTip.textContent = `已生成 ${res.files.length} 场，共 ${fmtN(res.total)} 条（用时 ${Math.round(res.elapsed || 0)} 秒）`;
      });
    }catch(e){
      actTip.textContent = '生成失败：' + (e.message || e);
      REPLAY_STATE.job = null; REPLAY_STATE.doneN = 0; REPLAY_STATE.cur = '';
      saveReplayState();
    }finally{
      stop();
    }
  };

  function drawResult(r, box){
    const c3 = box || resultBox;
    c3.classList.remove('hidden');
    clear(c3);
    const head = el('div','mb-3 flex flex-wrap items-baseline gap-2');
    head.appendChild(el('h2','text-sm font-semibold text-foreground','生成结果'));
    head.appendChild(el('span','text-[11px] text-muted-foreground',
      `${r.name || ''} · 字典 ${fmtN((r.dict && r.dict.archive) || 0)} 人（仅归档观众）`));
    c3.appendChild(head);

    if(r.approx){
      const warn = el('div','mb-3 rounded-lg border border-[var(--chart-3)]/40 bg-[var(--chart-3)]/10 px-3 py-2 text-[11px] leading-relaxed');
      warn.textContent = `有 ${r.approx} 场库里有记录、但拿不到原始弹幕（目录不存在或只剩封面）。` +
        '开播时间取自场次记录（准确），弹幕只能靠 crc32 反查 uid；这类导入属于补数据，' +
        '条数可能少于原场，如果原件还在备份里，先找回来再导更稳。';
      c3.appendChild(warn);
    }

    const kpi = el('div','mb-3 grid grid-cols-2 gap-2 sm:grid-cols-5');
    [[fmtN(r.total), '弹幕总数'], [fmtN(r.exact), '文本对齐(原时间/uid)'],
     [fmtN(r.hit), 'crc32 反查'], [fmtN(r.miss), 'uid=0'],
     [Math.min(100, (r.exact + r.hit) * 100 / Math.max(r.total, 1)).toFixed(1) + '%', '合计命中']]
      .forEach(([v, k])=>{
        const b = el('div','rounded-lg border border-border/40 bg-background/40 px-2 py-1.5');
        b.appendChild(el('div','text-sm font-semibold tabular-nums text-foreground', v));
        b.appendChild(el('div','text-[10px] text-muted-foreground', k));
        kpi.appendChild(b);
      });
    c3.appendChild(kpi);

    const list = el('div','overflow-auto rounded-lg border border-border/40');
    const t = el('table','w-full border-collapse text-[11px]');
    const th = el('tr','bg-muted/40 text-left');
    ['bvid', '标题', '条数', '对齐', 'crc', 'uid=0', '开播时间'].forEach(x=>{
      th.appendChild(el('th','px-2 py-1.5 font-medium text-muted-foreground', x));
    });
    const thead = el('thead'); thead.appendChild(th); t.appendChild(thead);
    const tb = el('tbody');
    r.files.forEach(f=>{
      const tr = el('tr','border-b border-border/30 last:border-0');
      tr.appendChild(el('td','px-2 py-1.5 font-mono text-[10px] text-muted-foreground', f.bvid));
      const tdT = el('td','px-2 py-1.5');
      tdT.appendChild(el('div','truncate', (f.title || '').slice(0, 46)));
      if(f.approx){
        const w = el('span','ml-1 text-[10px] text-[var(--chart-3)]','⚠ 无原始数据');
        w.title = '库里这场没有原始弹幕，时间来自场次记录，数据只能靠 crc 反查';
        tdT.appendChild(w);
      }
      tr.appendChild(tdT);
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums', fmtN(f.count)));
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums', fmtN(f.exact || 0)));
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums', fmtN(f.hit || 0)));
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums', fmtN(f.miss || 0)));
      tr.appendChild(el('td','px-2 py-1.5 tabular-nums text-muted-foreground', f.start ? fmtDT(f.start * 1000) : ''));
      tb.appendChild(tr);
    });
    t.appendChild(tb);
    list.appendChild(t);
    c3.appendChild(list);

    const foot = el('div','mt-3 flex flex-wrap items-center gap-2');
    const dl = a('/api/replay/zip?name=' + encodeURIComponent(r.zip),
      'h-8 rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90',
      '下载压缩包（' + r.zip + '）');
    dl.download = r.zip;
    foot.appendChild(dl);
    const impBtn = el('button','h-8 rounded-lg border border-border/60 bg-card/60 px-3 py-1.5 ' +
                             'text-xs font-medium hover:bg-muted','一键导入');
    impBtn.title = '跳到「导入导出」页，自动拿这个包探测并导入（不用再选文件）';
    impBtn.onclick = ()=>{ location.hash = '#/transfer?auto=' + encodeURIComponent(r.zip); };
    foot.appendChild(impBtn);
    foot.appendChild(el('span','text-[11px] text-muted-foreground',
      '一键导入会直接读磁盘上这个包，不经过浏览器下载'));
    c3.appendChild(foot);
    c3.scrollIntoView({behavior:'smooth', block:'start'});
  }

  /* ---- 页面重进恢复：不重新拉网络，直接按上次的状态把界面画回来 ---- */
  function restoreFromState(){
    const st = REPLAY_STATE;
    if(!st || !st.info || !(st.replays || []).length) return;
    info = st.info;
    replays = st.replays || [];
    mode = st.mode || 'all';
    picked.clear();
    (st.picked || []).forEach(bv=> picked.add(bv));
    tip.textContent = `${info.name || ('uid ' + info.uid)} · 房间 ${info.room_id || '?'} · ` +
                      `回放 ${replays.length} 条（已恢复上次状态）`;
    c2.classList.remove('hidden');
    c4.classList.remove('hidden');
    segWrap.innerHTML = '';
    segWrap.appendChild(seg([['all','全部'], ['done','已归档'], ['meta','有记录·无数据'],
                             ['new','未归档']], mode, v=>{ mode = v; draw(); saveState(); }));
    draw();
    applyRestoredStarts();
    if(st.result){
      drawResult(st.result);
      actTip.textContent = `已生成 ${st.result.files.length} 场，共 ${fmtN(st.result.total)} 条（上次的结果）`;
    }
    // 正在跑的任务：把提示恢复出来，并接着轮询进度
    if(st.job){
      buildBusy = true;
      buildBtn.disabled = true;
      buildBtn.textContent = '生成中…';
      // 离开页面前最后一次进度先显示出来，别闪一下空白
      const n0 = st.jobTotal || 0, d0 = st.doneN || 0;
      const pct0 = n0 ? Math.round(d0 * 100 / Math.max(n0, 1)) : 0;
      actTip.textContent = `生成中 ${d0}/${n0}（${pct0}%）` +
        (st.cur ? ' · ' + st.cur : '') + ' — 正在恢复进度…';
      const stopRestorePoll = ()=>{
        if(REPLAY_TIMER){ clearInterval(REPLAY_TIMER); REPLAY_TIMER = null; }
        buildBusy = false;
        buildBtn.textContent = '生成 XML';
        paintCounts();
      };
      const pollJob = async ()=>{
        if(!buildBtn.isConnected){ stopRestorePoll(); return; }   // 又离开了：停轮询
        const jid = REPLAY_STATE.job;
        if(!jid){ stopRestorePoll(); return; }
        try{
          const j = await rpJSON('/api/replay/job?id=' + encodeURIComponent(jid));
          if(!buildBtn.isConnected){ stopRestorePoll(); return; }
          const n = j.total || st.jobTotal || 0, d = j.done_n || 0;
          const pct = n ? Math.round(d * 100 / Math.max(n, 1)) : 0;
          actTip.textContent = j.done ? '' :
            (`生成中 ${d}/${n}（${pct}%）` + (j.current ? ' · ' + j.current : '') +
             ' — 别重复点，多点会起第二份任务');
          st.jobTotal = n; st.doneN = d; st.cur = j.current || '';
          if(!j.done) saveReplayState();
          if(j.done){
            stopRestorePoll();
            st.job = null; saveReplayState();
            if(j.ok === false || (j.result && j.result.ok === false)){
              actTip.textContent = '生成失败：' + (j.error || (j.result && j.result.error) || '');
            }else if(j.result){
              drawResult(j.result);
              st.result = j.result; saveState();
              actTip.textContent = `已生成 ${j.result.files.length} 场，共 ${fmtN(j.result.total)} 条（用时 ${Math.round(j.result.elapsed || 0)} 秒）`;
            }
          }
        }catch(e){
          // 任务过期/服务重启：别一直挂着
          stopRestorePoll();
          st.job = null; saveReplayState();
          actTip.textContent = '上次的生成任务已结束或失效（可重新点「生成 XML」）';
        }
      };
      pollJob();
      REPLAY_TIMER = setInterval(pollJob, 1500);
    }
  }

  if(qs.get('uid')){ inp.value = qs.get('uid'); REPLAY_STATE.uid = String(qs.get('uid')); saveReplayState(); run(qs.get('uid')); }   // 带 uid 直接开始查
  else if(REPLAY_STATE.info && (REPLAY_STATE.replays || []).length) restoreFromState();
  else if(REPLAY_STATE.uid){ inp.value = REPLAY_STATE.uid; run(REPLAY_STATE.uid); }   // 有 uid 但列表没缓存：重拉一次
}


async function route(){
  const h = location.hash.slice(1) || '/';
  const [path, query] = h.split('?');
  const qs = new URLSearchParams(query || '');
  setNav(path);

  // 停掉上一页的轮询（视图会被收起来，继续轮询只会对着隐藏节点刷）
  clearRecTimer();
  clearRecLiveTimer();
  if(REPLAY_TIMER){ clearInterval(REPLAY_TIMER); REPLAY_TIMER = null; }

  const key = viewKeyOf(path, qs);
  const fresh = swapView(key);
  if(!fresh){
    // swapView 已经恢复了一次滚动；这里再同步兜底一次，避免某些浏览器 rAF 还没跑就被哈希跳转覆盖
    window.scrollTo(0, (VIEW_CACHE.get(key) || {}).scroll || 0);
    return;
  }
  window.scrollTo(0, 0);
  try{
    let m;
    if(path === '/' || path === ''){ document.title = 'BiliLiveDanmakuRec'; await pageHome(); }
    else if(path === '/channels') await pageChannels();
    else if((m = path.match(/^\/channel\/(\d+)$/))) await pageChannel(m[1]);
    else if((m = path.match(/^\/live\/([^/]+)$/))) await pageLive(m[1]);
    else if((m = path.match(/^\/user(?:\/(\d+))?$/))) await pageUser(m[1] || '');
    else if(path === '/search') await pageSearch(qs.get('q') || '', qs.get('types') || '0',
        { channel: qs.get('channel') || '', uname: qs.get('uname') || '', uid: qs.get('uid') || '', exact: qs.get('exact') === '1' });
    else if(path === '/query'){ document.title = '查询 · BiliLiveDanmakuRec'; await pageQuery(); }
    else if(path === '/blind'){ document.title = '盲盒盈亏 · BiliLiveDanmakuRec'; await pageBlind(); }
    else if(path === '/redpacket'){ document.title = '红包统计 · BiliLiveDanmakuRec'; await pageRedpacket(); }
    else if(path === '/settings'){ document.title = '参数设置 · BiliLiveDanmakuRec'; await pageSettings(); }
    else if(path === '/transfer'){ await pageTransfer(qs); }
    else if(path === '/replay'){ await pageReplay(qs); }
    else if(path === '/compare'){ await pageCompare(qs); }
    else if(path === '/recorder'){ document.title = '录制 · BiliLiveDanmakuRec'; await pageRecorder(); }
    else if((m = path.match(/^\/rec\/([A-Za-z0-9_\-]+)$/))) await pageRecLive(m[1]);
    else { clear(app); app.appendChild(emptyBox('页面不存在')); }
  }catch(e){
    clear(app);
    app.appendChild(emptyBox('出错了：' + e.message));
  }
  // 异步渲染完成后兜底：有些页面 await 后还会继续 append，这里不做额外动作
}

// 全局搜索框已移除，查询入口统一走导航「查询」页
;
window.addEventListener('hashchange', route);
loadStatus(); setInterval(loadStatus, 30000);
route();

/* ---------- 渲染错误兜底：页面卡在「加载中…」时把真正的报错显示出来 ----------
   正常情况下路由里已有 try/catch；但脚本级异常（例如某个辅助函数在渲染前抛错）不会
   走到那里，页面就停在初始的「加载中…」占位。这里监听全局错误，只要主区还是占位，
   就把错误信息替换上去，方便一眼看出卡在哪。 */
function __showFatal(msg){
  try{
    const mainEl = document.querySelector('main');
    if(!mainEl) return;
    const ph = mainEl.firstChild;
    if(!ph) return;
    if(!(ph.textContent || '').includes('加载中')) return;   // 页面已正常渲染过，不覆盖
    clear(mainEl);
    mainEl.appendChild(el('div',
      'flex flex-col items-center justify-center gap-2 rounded-xl border border-[var(--destructive)]/40 bg-card/40 py-16 text-sm text-muted-foreground',
      '页面渲染出错：' + msg));
  }catch(e){}
}
window.addEventListener('error', e=>{
  if(e && e.message) __showFatal(e.message);
});
window.addEventListener('unhandledrejection', e=>{
  const r = e && e.reason;
  if(r && r.message) __showFatal(r.message);
});

/* ---------- 顶部「其他」下拉：别让它一直挂着 ----------
   <details> 只有在点 summary 时才切换，点别处 / 换页 / 鼠标移开都不会收起，
   常见现象是菜单开着、人已经在别的页面了。这里补三种收起的时机。 */
(function navMoreAutoClose(){
  const nm = document.getElementById('navMore');
  if(!nm) return;
  const close = ()=>{ if(nm.open) nm.open = false; };
  // 1) 点外面（含点导航别的入口）
  document.addEventListener('click', e=>{ if(!nm.contains(e.target)) close(); }, true);
  // 2) 路由切换（同一个 hash 点两次不会触发，所以下面还补了「点链接就收」）
  window.addEventListener('hashchange', close);
  // 3) 鼠标移开：留 300ms，别在从 summary 移到子菜单的瞬间就关
  let t = null;
  nm.addEventListener('mouseleave', ()=>{ t = setTimeout(close, 300); });
  nm.addEventListener('mouseenter', ()=>{ if(t){ clearTimeout(t); t = null; } });
  // 4) 点菜单里的链接立刻收（哪怕 hash 没变）
  nm.addEventListener('click', e=>{ if(e.target.closest('a')) close(); });
})();
