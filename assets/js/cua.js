/* A local simulation. Times are milliseconds in the four prerecorded example commands.
   Speech and actions deliberately overlap. Each frame must also work after a seek. */
(() => {
  'use strict';
  const root = document.querySelector('.cua-player');
  const find = s => root.querySelector(s);
  const all = s => [...root.querySelectorAll(s)];
  const { smooth, clamp } = window.Genie;
  const progress = (t, a, b) => clamp((t - a) / (b - a), 0, 1);
  const ease = (t, a, b) => smooth(progress(t, a, b));
  const mix = (a, b, k) => a + k * (b - a);
  const text = (el, value) => { if (el.textContent !== value) el.textContent = value; };
  const make = (name, parent, label = '') => {
    const el = document.createElement(name);
    el.textContent = label;
    parent.append(el);
    return el;
  };
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const seek = find('.cua-seek'), play = find('.cua-play'), extra = find('.cua-swap');
  const sound = find('.cua-audio'), cursor = find('.cua-cursor'), face = find('.cua-orb');
  const status = find('.cua-status'), counter = find('.cua-counter'), menu = find('.cua-menu strong');
  const orb = window.Genie.createOrb({ mood: 'listen', sleepAfter: 0, glow: .92 });
  const ctx = face.getContext('2d');
  const audio = new Audio();
  audio.preload = 'none';
  let scene, lines, marks, time = 0, frame, previous, revision = 0;
  let audioSeek = false;
  let playing = false, active = false, audible = false, visible = false, variant = false;
  const clicks = Array.from({length: 9}, (_, i) => 4260 + 224 * i);
  const hits = [1830, 2130, 2410, 2680, 2960, 3410, 3680, 3950, 4210, 4490];
  // [start of phrase, spoken text, frame that shows the requested effect]
  const scenes = {
    files: {
      speech: 9955, end: 12200, draw: files,
      phrases: [[0,'打开访达，',1090],[880,'进下载目录，',2270],[1990,'找一下 PDF，',3140],
        [3000,'看看有几份。',4500],[4000,'把页数和大小列出来，',6200],
        [5690,'再打开最新的两份，',7850],[7160,'左右各放一份。',9780],[8350,'最后打开 QQ 音乐。',11600]],
      actions: [[690,1620],[1830,2450],[2860,3710],[3860,4490],[5440,6910],[7020,8180],[8280,9930],[10100,11150]],
      options: ['插一句，左右换一下','再说一句，换回来'],
    },
    calc: {
      intro: '能一口气做完的步骤，Genie 会提前排好顺序。比如这道算式，它一次安排好 9 次按键，按完再核对结果。',
      speech: 5016, end: 7940, draw: calculator,
      phrases: [[0,'打开计算器，',1230],[880,'帮我算一下，',1680],[1810,'一百二十三乘以四十五，',5500],
        [3490,'再加六，',5900],[4150,'等于多少？',6850]],
      actions: [[730,1340], ...clicks.map(at => [at,at + 215]), [6350,7050]],
      options: ['慢放这组按键','恢复原速'],
    },
    pop: {
      intro: '目标一直在动，落点也得跟着变。看 Genie 追着两排气球连续点击，或接过鼠标，试试自己能多快点完。',
      speech: 4386, end: 6200, draw: balloons,
      phrases: [[0,'快，把这排气球都点破！',3030],[2200,'还有右边那几个，',3830],[3310,'别让它们飞走了。',4700]],
      actions: hits.map(at => [at - 140,at + 90]),
      options: ['我来点一轮','让 Genie 来点'],
    },
    art: {
      intro: '描述一个图案，Genie 就能把它画在桌面卡片上。想让蝴蝶飞出卡片？再说一句，让星光铺满整个屏幕。',
      speech: 6365, end: 10300, draw: artwork,
      phrases: [[0,'给我做张桌面卡片，',2260],[1730,'用星光画一只蝴蝶。',4440],
        [3410,'再让它飞出卡片，',5830],[4730,'把整个屏幕都变成星空。',9060]],
      actions: [[1490,2540],[3060,4490],[4660,6270],[6290,9560]],
      options: ['换一朵星光花','换回星光蝴蝶'],
    },
  };
  function pointer(x, y, amount = 1, scale = 1) {
    cursor.style.left = x + '%';
    cursor.style.top = y + '%';
    cursor.style.opacity = amount;
    cursor.style.transform = `translate(-9%,-7%) scale(${scale})`;
  }
  function report(step, total, label) {
    root.dataset.step = step;
    text(counter, `${String(step).padStart(2,'0')} / ${String(total).padStart(2,'0')}`);
    text(status, label);
  }
  function files(t) {
    const n = scenes.files.actions.filter(([at]) => t >= at).length;
    const checking = t >= 8650 && t < 9510;
    root.classList.toggle('is-checking', checking);
    const finder = find('.cua-finder');
    const opening = ease(t,690,1010), books = ease(t,7020,7570), split = ease(t,8280,8720);
    finder.classList.toggle('cua-filtered', n >= 3);
    finder.style.opacity = opening * (1 - books);
    finder.style.transform = `translateY(${(1 - opening + books) * 10}%) scale(${.87 + .13 * opening - books * .14})`;
    text(find('.cua-toolbar b'), n >= 2 ? '下载' : '最近使用');
    text(menu, n === 8 ? 'QQ 音乐' : n >= 6 ? '预览' : '访达');
    const list = find('.cua-report'), card = ease(t,5440,5750) - ease(t,6860,7120);
    list.style.opacity = card;
    list.style.transform = `translateX(${(1 - card) * 25}%)`;
    const correction = split * (1 - ease(t,9250,9760));
    [find('.cua-alpine'),find('.cua-coast')].forEach((book,i) => {
      const shown = i ? ease(t,7280,7780) : books;
      const x = mix(i ? 77 : 23, (i !== Number(variant) ? 104.35 : 0), split) - i * correction * 8;
      const y = (1 - shown) * 40 + i * correction * 6;
      const angle = (i ? 4 : -4) * (1 - split);
      book.style.opacity = shown;
      book.style.transform = `translate(${x}%,${y}%) rotate(${angle}deg) scale(${.72 + shown * .22 + split * .06 - i * correction * .09})`;
    });
    const music = ease(t,10100,10540);
    find('.cua-music').style.opacity = music;
    find('.cua-music').style.transform = `translateY(${(1 - music) * 80}%)`;
    face.style.left = (46 + 26 * books) + '%';
    const route = [[0,55,66],[780,40,61],[1820,21,54],[2790,77,22],[3830,50,43],[5450,32,47],
      [6820,36,37],[7350,46,49],[8180,62,19],[8730,88,24],[9220,92,85],[9800,96,95]];
    const j = route.findLastIndex(([at]) => t >= at);
    const [at,x,y] = route[j], [until,dx,dy] = route[j+1] || [t+1,x,y];
    const k = ease(t,Math.max(at,until - 480),until);
    pointer(mix(x,dx,k),mix(y,dy,k),1 - ease(t,9660,9940));
    const captions = ['正在听你说','打开访达，继续听','已进入下载目录','已筛出 PDF 文件','下载里有 4 份 PDF',
      '已列出每份文件的页数和大小','打开最新的两份 PDF','左右各一份，已核对窗口位置','已打开 QQ 音乐，保留分屏'];
    report(n,8,checking ? '右边还留着空隙，正在调整' : n === 7 && t < 8650 ? '正在左右分屏' : variant && n >= 7 ? '已换位，海岸图志在左边' : captions[n]);
  }

  const keypad = find('.cua-calculator div'), batch = find('.cua-batch');
  const keys = ['AC','±','%','÷','7','8','9','×','4','5','6','−','1','2','3','+','0','.','='];
  const pads = new Map(keys.map(key => [key,make('span',keypad,key)]));
  const sequence = [...'123×45+6='];
  const indicators = sequence.map(key => make('b',find('.cua-batch div'),key));
  const displays = ['0','1','12','123','123','4','45','5,535','6','5,541'];
  function calculator(t) {
    const n = clicks.filter(at => t >= at).length;
    const pressed = n > 0 && t - clicks[n-1] < 140;
    const pad = find('.cua-calculator');
    const open = ease(t,730,1090);
    pad.style.opacity = open;
    pad.style.transform = `translateY(${(1 - open) * 20}%)`;
    text(find('.cua-calculator small'), sequence.slice(0,n).join(' '));
    text(find('.cua-calculator strong'), displays[n]);
    const ready = t >= 4120;
    batch.style.opacity = .42 + .58 * ease(t,540,1350);
    text(find('.cua-batch small'), ready ? '一次规划 · 连按 9 键' : '听取算式');
    text(find('.cua-batch strong'), t < 1810 ? '…' : t < 2600 ? '123' : t < 3470 ? '123 × 45' : t < 4030 ? '123 × 45 +' : '123 × 45 + 6' + (n === 9 ? ' = 5,541' : ''));
    text(find('.cua-batch span'), ready ? `ops_group   ${n} / 9` : '');
    keypad.querySelector('.pressed')?.classList.remove('pressed');
    if (pressed) pads.get(sequence[n-1]).classList.add('pressed');
    indicators.forEach((key,i) => {
      key.style.visibility = ready ? 'visible' : 'hidden';
      key.classList.toggle('done',i < n);
    });
    // Use measured centers so even the wide zero and compact mobile grid line up.
    const center = i => {
      const r = pads.get(sequence[i]).getBoundingClientRect(), desk = find('.cua-desktop').getBoundingClientRect();
      return [(r.left + r.width/2 - desk.left) / desk.width * 100,(r.top + r.height/2 - desk.top) / desk.height * 100];
    };
    const from = n ? center(n-1) : [47,52], to = n < 9 ? center(n) : from;
    const k = n < 9 ? ease(t,clicks[n] - (n ? 112 : 390),clicks[n]) : 1;
    pointer(mix(from[0],to[0],k),mix(from[1],to[1],k),ease(t,3750,3970) - ease(t,6220,6570),pressed ? .79 : 1);
    report(n,9,t >= 6350 ? '已核对计算器结果，等于 5,541' : n ? `连按第 ${n} 键　${sequence[n-1]}` : ready ? '9 次按键，合成一组执行' : t < 730 ? '正在听你说' : '已打开计算器，继续听算式');
  }

  // The pointer and the moving buttons use the same trajectory at the moment of impact.
  const palette = ['#ff577e','#ffb731','#7c65fa','#37d7be','#ff8655','#fa68b5','#76dd4a','#ff5854','#ffc540','#875afa'];
  const targets = palette.map((color,i) => {
    const el = make('button',find('.cua-targets'));
    el.type = 'button';
    el.style.setProperty('--paint',color);
    el.setAttribute('aria-label',`点破第 ${i+1} 个气球`);
    el.addEventListener('click',() => {
      if (!variant || scene !== scenes.pop || !playing) return;
      popped[i] = time;
      render(time);
      if (popped.every(Number.isFinite)) setPlaying(false);
    });
    return el;
  });
  let popped = [];
  function targetAt(i,t) {
    const next = i >= 5;
    const x = 8.5 + i*9.2 + 1.6 * Math.sin(t/570 + i * 3);
    const y = i % 2 ? 73 : 43;
    return [x, y + Math.cos(t/480 + i) * 2 - (variant ? 0 : (t - (next ? 3030 : 1260)) * .009)];
  }
  function surface(canvas) {
    const d = Math.min(2,window.devicePixelRatio || 1);
    const w = Math.max(1,Math.round(canvas.clientWidth*d)), h = Math.max(1,Math.round(canvas.clientHeight*d));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const g = canvas.getContext('2d');
    g.clearRect(0,0,w,h);
    return {g,w,h};
  }
  function balloons(t) {
    const times = variant ? popped : hits, n = times.filter(at => at <= t).length;
    const {g,w,h} = surface(find('[data-layer=pop] canvas'));
    g.setLineDash([]);
    targets.forEach((el,i) => {
      const at = times[i], age = t - at;
      el.disabled = !variant;
      el.hidden = age >= 0 || (!variant && i >= 5 && t < 2110);
      if (!el.hidden) {
        const [x,y] = targetAt(i,t);
        el.style.left = x + '%';
        el.style.top = (y + (!variant && i >= 5 ? 75 * (1-ease(t,2110,3070)) : 0)) + '%';
        el.style.setProperty('--tilt',`${Math.sin(t/530+i)*9}deg`);
      } else if (age >= 0 && age < 520) {
        const [x,y] = targetAt(i,at), k = age / 520;
        g.save(); g.translate(x*w/100,y*h/100);
        g.globalAlpha = 1 - k;
        g.lineWidth = w * .004;
        g.strokeStyle = 'white'; g.beginPath(); g.arc(0,0,w * (.034 + k * .09),0,Math.PI*2); g.stroke();
        for (let j = 0; j < 16; j++) {
          const angle = j * 2.4, distance = w * (.034 + Math.sqrt(k) * (.06 + j%3 * .036));
          g.fillStyle = j % 2 ? palette[i] : '#fff6c4';
          g.fillRect(Math.cos(angle)*distance,Math.sin(angle)*distance + k*k*h*.1,w*.009,w*.009);
        }
        g.restore();
      }
    });
    if (!variant) {
      const [x,y] = n ? targetAt(n-1,hits[n-1]) : [46,47];
      const [dx,dy] = n < 10 ? targetAt(n,hits[n]) : [x,y];
      const u = n < 10 ? ease(t,hits[n] - (n ? 204 : 490),hits[n]) : 1;
      const px = mix(x,dx,u), py = mix(y,dy,u);
      const age = t - hits[n-1];
      pointer(px,py,ease(t,1040,1450) - ease(t,4590,4820), age < 85 ? .78 : 1);
      if (n && n < 10) {
        g.strokeStyle = '#fff9'; g.lineWidth = w*.0025; g.setLineDash([w*.006,w*.008]);
        g.beginPath(); g.moveTo(x*w/100,y*h/100); g.lineTo(px*w/100,py*h/100); g.stroke();
      }
    } else pointer(0,0,0);
    const won = n === 10;
    text(find('.cua-score'),`${variant ? '你' : 'Genie'}　${n} / 10`);
    find('.cua-win').hidden = !won;
    find('.cua-win').style.transform = `translate(-50%,-50%) scale(${variant ? 1 : ease(t,4600,4980)})`;
    report(n,10,won ? '两排气球全部点破' : variant ? (t >= duration() ? '时间到，点重播再试一次' : '轮到你了，点一下移动的气球') :
      n === 0 ? '跟踪第一排气球的位置' : n < 5 ? `连续命中 ${n} 个，继续追踪` : n === 5 ? '第一排清空，转向右边' : `右边还剩 ${10-n} 个`);
  }

  // Fixed seeds keep individual points stable when scrubbing or resizing the canvas.
  const tau = Math.PI*2;
  const noise = i => { const v = Math.sin(i*12.9898 + 72.51)*43758.5453; return v - Math.floor(v); };
  const dust = Array.from({length: 3000},(_,i) => {
    const a = tau*noise(i+10000), r = Math.sqrt(noise(i+4000));
    const wing = Math.exp(Math.cos(a)) - 2*Math.cos(4*a) + Math.sin(a/12)**5;
    const petal = .48 + .52*Math.abs(Math.cos(3.5*a));
    return {a,r,x:noise(i),y:noise(i+8000),wing:wing*.27,petal,seed:noise(i+13000)};
  });
  function artwork(t) {
    const card = find('.cua-art'), entry = ease(t,1490,2140), full = ease(t,4750,6380);
    const show = ease(t,3040,4310), clock = t / 1000;
    card.style.opacity = entry;
    card.style.left = `${19*(1-full)}%`;
    card.style.width = `${62+38*full}%`;
    card.style.height = `${77+23*full}%`;
    card.style.top = `${16*(1-full) + 12*(1-entry)}%`;
    card.style.borderRadius = `${2*(1-full)}cqw`;
    text(find('.cua-art strong'), variant ? '星光花' : '星光蝴蝶');
    text(find('.cua-art small'),variant ? 'GENIE　 /　 02' : 'GENIE　 /　 01');
    const {g,w,h} = surface(find('.cua-art canvas'));
    const radius = h*.43, x = w*(.51+.1*full*Math.sin(clock*1.8)), y = h*(.52+.05*full*Math.cos(clock*2.6));
    const glow = g.createRadialGradient(x,y,0,x,y,w*.72);
    glow.addColorStop(0,variant ? '#663358' : '#213c73');
    glow.addColorStop(.46,variant ? '#261840' : '#211c4d');
    glow.addColorStop(1,'#050b1c');
    g.fillStyle = glow; g.fillRect(0,0,w,h);
    g.globalCompositeOperation = 'lighter';
    const colors = variant ? ['#ff965d','#ff5e9b','#ffe6b9','#d069dd'] : ['#9c7bff','#50e6ff','#fff6f3','#6b77ef'];
    const flap = .9 + .1*Math.cos(clock*5);
    dust.forEach(({a,r,wing,petal,seed,x:sx,y:sy},i) => {
      const sparkle = .65 + .35*Math.sin(clock*3 + a*8);
      let px = sx*w, py = sy*h, size = Math.max(.8,h * (.0018 + .0045*seed));
      if (i >= 450) {
        const u = smooth(show*1.6 - seed*.6);
        const angle = variant ? a + clock*.29 : a;
        const dist = radius * (variant ? petal : wing) * (i%3 ? r : .97 + .03*r);
        px = mix(px,x + Math.sin(angle)*dist*(variant ? 1 : flap*1.24),u);
        py = mix(py,y - Math.cos(angle)*dist,u);
        g.globalAlpha = (.34 + .66*sparkle) * u;
      } else {
        g.globalAlpha = .18 + sparkle * (.28 + .42*full);
        py = ((sy + clock*.013) % 1)*h;
      }
      g.fillStyle = colors[i%4];
      g.fillRect(px,py,size,size);
      if (i%33 === 0) {
        g.globalAlpha *= .52;
        g.fillRect(px - size*2,py,size*5,size*.56);
        g.fillRect(px,py - size*2,size*.56,size*5);
      }
    });
    g.globalAlpha = 1; g.globalCompositeOperation = 'source-over';
    const n = scenes.art.actions.filter(([at]) => t >= at).length;
    const shape = variant ? '星光花' : '星光蝴蝶';
    report(n,4,['听取卡片要求','在桌面上生成画布卡片',`用粒子绘制${shape}`,'从卡片展开到整个桌面','星光已铺满模拟桌面'][n]);
  }

  // Player. With sound enabled the narration drives the playhead. After its last
  // sample the action track continues, including verification and the final pose.
  for (let i = 0; i < 20; i++) {
    const bar = make('i',find('.cua-wave'));
    bar.style.setProperty('--bar',`${5 + Math.abs(Math.sin(i*1.4)*Math.cos(i*.42))*18}px`);
    bar.style.setProperty('--delay',`${-i*.17}s`);
  }
  const manual = () => scene === scenes.pop && variant;
  const rate = () => scene === scenes.calc && variant ? .35 : 1;
  const useAudio = () => audible && !variant && time < scene.speech;
  const duration = () => manual() ? 15000 : scene.end;
  function track(selector, intervals) {
    const rail = find(selector);
    rail.replaceChildren();
    return intervals.map(([from,to]) => {
      const mark = make('i',rail);
      mark.style.left = `${from / scene.end * 100}%`;
      mark.style.width = `${(to - from) / scene.end * 100}%`;
      return {mark,from};
    });
  }
  function render(t) {
    time = clamp(t,0,duration());
    seek.value = time;
    const speaking = time < scene.speech && !variant;
    const current = scene.phrases.findLastIndex(([at]) => time >= at);
    const start = scene.phrases[current][0], until = scene.phrases[current+1]?.[0] ?? scene.speech;
    root.classList.toggle('is-speaking',speaking);
    text(find('.cua-channel span'),manual() ? '你的回合' : speaking && playing ? '你在说' : '你的指令');
    lines.forEach((line,i) => {
      const on = current === i && speaking;
      line.setAttribute('aria-pressed',on);
      line.classList.toggle('done',i < current || !speaking);
      if (on) line.style.setProperty('--spoken',`${100 * progress(time,start,until-90)}%`);
    });
    marks.forEach(({mark,from}) => mark.classList.toggle('done',time >= from));
    scene.draw(time);
    text(find('.cua-time'),`${(time/1000).toFixed(1)} / ${(duration()/1000).toFixed(1)}s`);
    seek.setAttribute('aria-valuetext',`${(time/1000).toFixed(1)} 秒，${status.textContent}`);
    const mood = root.classList.contains('is-checking') ? 'think' : speaking ? 'listen' : time >= duration() ? 'idle' : 'work';
    orb.set({mood});
    ctx.clearRect(0,0,128,128);
    if (speaking && playing) orb.hear(.5 + .4*Math.sin(time/93));
    orb.draw(ctx,64,64,6.2,performance.now());
  }
  function tick(now) {
    const delta = previous ? Math.min(120,now-previous) * rate() : 0;
    previous = now;
    if (audible && !variant && !audio.ended && !audio.paused) {
      render(audio.currentTime*1000);
    } else render(time+delta);
    if (time >= duration()) setPlaying(false);
    else frame = requestAnimationFrame(tick);
  }
  function setSound(on, failed = false) {
    audible = on;
    sound.setAttribute('aria-pressed',on);
    sound.setAttribute('aria-label',on ? '静音' : '播放示例语音');
    text(sound.querySelector('span'),failed ? '重试' : on ? '静音' : '听指令');
  }
  function setPlaying(on) {
    const token = ++revision;
    playing = on;
    active = on && visible && !document.hidden;
    previous = 0;
    cancelAnimationFrame(frame);
    root.classList.toggle('is-playing',active);
    const finished = time >= duration() || (manual() && popped.every(Number.isFinite));
    play.setAttribute('aria-label',on ? '暂停演示' : finished ? '重播演示' : '播放演示');
    play.querySelector('path').setAttribute('d',on ? 'M5 3h3v14H5zM12 3h3v14h-3z' : 'M5 3l12 7-12 7z');
    text(find('.cua-channel span'),manual() ? '你的回合' : root.classList.contains('is-speaking') && on ? '你在说' : '你的指令');
    if (active && useAudio()) {
      // A plain resume should not seek. Some static servers can't seek before
      // the entire clip is buffered and would reset the current time to zero.
      if (audioSeek) audio.currentTime = time / 1000;
      audioSeek = false;
      audio.play().catch(() => { if (token === revision) setSound(false,true); });
    } else audio.pause();
    if (active) frame = requestAnimationFrame(tick);
  }
  function jump(t, run = false) {
    root.classList.remove('is-swapping');
    audioSeek = true;
    render(t);
    setPlaying(run);
  }
  function option(on) {
    variant = on;
    extra.setAttribute('aria-pressed',variant);
    text(extra.querySelector('span'),scene.options[Number(on)]);
    root.classList.toggle('is-manual',manual());
    seek.max = duration();
    seek.disabled = manual();
    sound.disabled = manual();
    lines.forEach(line => { line.disabled = manual(); });
  }
  function restart() {
    if (manual()) popped = Array(10).fill(Infinity);
    else option(false);
    jump(0,true);
  }
  const intro = document.querySelector('.cua-intro p');
  const defaultIntro = intro.textContent;
  function select(mode) {
    if (scene) setPlaying(false);
    scene = scenes[mode];
    text(intro,scene.intro || defaultIntro);
    root.dataset.mode = mode;
    root.classList.remove('is-checking');
    audio.src = `assets/audio/cua-${mode}.m4a`;
    all('.cua-tabs button').forEach(tab => tab.setAttribute('aria-pressed',tab.dataset.mode === mode));
    all('.cua-layer').forEach(layer => { layer.hidden = layer.dataset.layer !== mode; });
    face.style.left = '';
    pointer(0,0,0);
    text(menu,{files:'访达',calc:'计算器',pop:'气球派对',art:'OpenGenie'}[mode]);
    const list = find('.cua-lines');
    list.replaceChildren();
    lines = scene.phrases.map(([,label,preview]) => {
      const line = make('button',list,label);
      line.type = 'button';
      line.addEventListener('click',() => jump(preview));
      return line;
    });
    const speech = scene.phrases.map(([at],i) => [at,scene.phrases[i+1]?.[0] ?? scene.speech]);
    marks = [...track('.cua-speech-track',speech), ...track('.cua-action-track',scene.actions)];
    option(false);
    jump(reduced.matches ? scene.end : 0,!reduced.matches);
  }
  all('.cua-tabs button').forEach(tab => tab.addEventListener('click',() => select(tab.dataset.mode)));
  play.addEventListener('click',() => {
    if (time >= duration() || (manual() && popped.every(Number.isFinite))) restart();
    else setPlaying(!playing);
  });
  sound.addEventListener('click',() => {
    setSound(!audible);
    if (audible) {
      option(false);
      jump(0,true);
    } else setPlaying(playing);
  });
  find('.cua-reset').addEventListener('click',restart);
  seek.addEventListener('input',() => {
    const t = Number(seek.value);
    if (scene === scenes.files && t < 8280) option(false);
    jump(t);
  });
  extra.addEventListener('click',() => {
    option(!variant);
    if (scene === scenes.files) {
      root.classList.add('is-swapping');
      render(Math.max(time,9800));
      setPlaying(false);
    } else if (scene === scenes.calc) jump(4060,true);
    else if (scene === scenes.art) jump(reduced.matches ? scene.end : 2980,!reduced.matches);
    else restart();
  });
  window.addEventListener('keydown',e => { if (visible && e.key === 'Escape') setPlaying(false); });
  document.addEventListener('visibilitychange',() => setPlaying(playing));
  reduced.addEventListener('change',() => setPlaying(false));
  select('files');
  new ResizeObserver(() => { if (!active) render(time); }).observe(find('.cua-desktop'));
  new IntersectionObserver(([entry]) => {
    const inView = entry.isIntersecting && entry.intersectionRatio >= .35;
    if (inView !== visible) { visible = inView; setPlaying(playing); }
  }, {threshold: [0,.35]}).observe(root);
})();
