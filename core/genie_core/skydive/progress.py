"""A transient non-speech card per operation. Never render model output, args or page text."""
from __future__ import annotations

import asyncio
import logging
import time
from uuid import uuid4

log = logging.getLogger('genie.skydive')
WEB = {'tab': '切换标签页', 'open': '加载网页', 'read': '读取页面', 'screenshot': '查看页面',
       'enter': '按回车', 'reload': '刷新页面', 'back': '后退', 'forward': '前进',
       'scroll': '滚动页面', 'click': '点击控件', 'type': '填写输入框'}
NATIVE = {'open': '后台打开应用或目录', 'click': '点击控件', 'press': '按下控件', 'key': '发送按键',
          'type': '输入文字', 'set_value': '设置内容', 'scroll': '滚动', 'window_frame': '调整窗口'}


class Progress:
    def __init__(self, bridge, label):
        self.bridge = bridge
        self.id = 'sky_' + uuid4().hex[:12]
        self.start = time.monotonic()
        self.label = label
        self.last_tool = ''
        self.web_visible = False
        self.web_label = ''
        self.failure = '未能核验，已停下'
        self.verified = 0
        self.closed = False
        self.timer = None
        self._draw(first=True)

    def _draw(self, first=False):
        elapsed = int(time.monotonic() - self.start)
        block = {'type': 'text', 'md': f'**{self.label}**\n\n已核验 {self.verified} 步 · {elapsed} 秒'}
        if first:
            self.bridge.fire('ui.card', id=self.id, card={'kind': 'glimpse', 'title': '操作进度', 'sigil': 'task',
                             'transient': True, 'dock': 'stay', 'blocks': [block]})
        else:
            # A patch, not a redraw: do not resurrect a dismissed card or wake a tucked one.
            self.bridge.fire('ui.card_patch', id=self.id, ops=[{'op': 'replace', 'at': 0, 'block': block}])
        if self.timer:
            self.timer.cancel()
        if not self.closed:
            self.timer = asyncio.get_running_loop().call_later(1, self._draw)

    def stage(self, label):
        if not self.closed:
            self.label = label
            self._draw()

    def tool(self, name, args):
        if name == 'browser':
            label = (self.web_label or ('可见 Chrome' if self.web_visible else '后台 Chrome')) + ' · ' + WEB.get(args.get('action'), '操作网页')
        elif name == 'ask_user':
            label = '等待你的确认'
        elif name == 'finder_lookup':
            label = '访达 · 核对目录内容'
        elif name == 'finder_present':
            label = '展示访达结果' if args.get('kind') == 'summary' else '显示桌面动效'
        elif name.startswith('act_'):
            label = NATIVE.get(name[4:], '操作界面')
        elif name.startswith('see_'):
            label = '读取界面'
        else:
            return
        self.stage(label)
        self.last_tool = label
        log.info('tool start id=%s stage=%s elapsed_ms=%d', self.id, label, 1000*(time.monotonic()-self.start))

    def finish(self, status):
        if self.closed:
            return
        self.closed = True
        if status == 'done':
            self.label = '已核验 · ' + (self.last_tool or self.label) if self.verified else '已结束'
        else:
            self.label = {'failed': self.failure, 'need_input': '等待你的确认',
                          'cancelled': '已停止', 'handoff': '转交后台处理'}.get(status, '未执行')
        self._draw()
        log.info('progress end id=%s status=%s verified=%d elapsed_ms=%d', self.id, status,
                 self.verified, 1000*(time.monotonic()-self.start))
        asyncio.get_running_loop().call_later(5 if status == 'failed' else 2.5,
                                               lambda: self.bridge.fire('ui.card_close', id=self.id))


# Fixed, local and click-through. No model, filename or document text enters executable markup.
_FIREWORKS = '''<style>body{margin:0;overflow:hidden;background:transparent}</style><canvas></canvas>
<script>
const c=document.querySelector('canvas'), g=c.getContext('2d'), start=performance.now();
const resize=()=>{c.width=innerWidth;c.height=innerHeight}; resize(); onresize=resize;
const bursts=[[.27,.35,0,'#ffc46a'],[.72,.39,.36,'#87e8ff'],[.49,.24,.86,'#ffaaca']];
function frame(now){
 const t=(now-start)/1000, s=Math.min(c.width,c.height);
 g.clearRect(0,0,c.width,c.height); g.lineCap='round'; g.lineWidth=2;
 for(const [x,y,delay,color] of bursts){
  const a=t-delay; if(a<0 || a>1.65)continue;
  g.globalAlpha=Math.min(1,1.65-a);g.strokeStyle=color;
  for(let i=0;i<86;i++){
   const r=i*2.39996, v=.15+.19*(i%17)/16;g.beginPath();
   for(const h of [Math.max(0,a-.066),a]){
    const d=s*v*(1-Math.exp(-1.75*h));
    g.lineTo(c.width*x+d*Math.cos(r),c.height*y+d*Math.sin(r)+.092*s*h*h);
   }g.stroke();
  }
 }
 if(t<2.6)requestAnimationFrame(frame);
}requestAnimationFrame(frame);
</script>'''


async def show_finding(ctx, kind, matches, *, summary=None):
    from ..tools import ToolError
    motion = kind == 'fireworks'
    if motion:
        card = {'kind': 'fullscreen', 'interactive': False, 'ttl': 3, 'transient': True,
                'blocks': [{'type': 'canvas', 'html': _FIREWORKS, 'fill': True}]}
    else:
        sample = list(matches)[:20]
        card = {'kind': 'glimpse', 'title': '访达 · 当前窗口', 'transient': True, 'dock': 'stay',
                'blocks': [{'type': 'text', 'md': f'可见 **{len(matches)}** 个匹配名称，列出其中 {len(sample)} 个。未核实整个目录。'},
                           {'type': 'code', 'text': '\n'.join(sample)}]}
    if summary:
        card.update(title='界面核对结果', blocks=[{'type': 'code', 'text': summary}])
    cid = 'sky_' + uuid4().hex[:12]
    ctx.task.cards.append(cid)
    await ctx.bridge.call('ui.card', id=cid, card=card)
    first = None
    for _ in range(7):
        await asyncio.sleep(.14)
        info = await ctx.bridge.call('ui.card_health', id=cid, snapshot=True)
        size, image = info.get('size', {}), info.get('snapshot')
        if (info.get('health') or {}).get('errors'):
            break
        if (info.get('shown') and info.get('state') == 'shown' and image
                and min(size.get('w', 0), size.get('h', 0)) > 0):
            if (motion and first and image != first) or (not motion and info.get('title') == card['title']):
                return
            first = image
    ctx.bridge.fire('ui.card_close', id=cid)
    raise ToolError('not_verified', '没能核实桌面展示。')
