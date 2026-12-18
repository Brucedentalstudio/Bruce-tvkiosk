// Nút nổi góc dưới bên trái: bấm để mở bảng, bấm lần nữa để xác nhận đổi chế độ.
// Hai bước để người đi ngang không đổi nhầm. Bảng tự đóng sau 8 giây.
// Dùng chung: content.js gọi trên trang Smilelog và Trình chiếu, music-bar.js trên tab Nghe nhạc, music.js trên trang nhạc.
// File có thể được nạp hai lần vào cùng một trang (hai mục content_scripts cùng khớp): chỉ khai báo, chỉ chạy một lần.
window.smilelogTvSwitch = window.smilelogTvSwitch || (() => {
  if (window.top !== window || window.smilelogTvSwitchOn || document.getElementById('smilelog-tv-switch')) return;
  window.smilelogTvSwitchOn = true;

  const LABEL = { full: 'Kho việc (màn chính)', tv: 'Màn TV sản xuất', training: 'Đào tạo (Ubuntu, LibreOffice)', media: 'Trình chiếu', music: 'Nghe nhạc' };
  const host = document.createElement('div');
  host.id = 'smilelog-tv-switch';
  host.style.cssText = 'position:fixed;left:12px;bottom:12px;z-index:2147483647';
  const root = host.attachShadow({ mode: 'closed' });
  root.innerHTML = `
    <style>
      :host { all: initial; }
      * { box-sizing: border-box; font: 500 14px/1.3 system-ui, "DejaVu Sans", sans-serif; }
      .pill { width: 36px; height: 36px; border-radius: 18px; border: 0; cursor: pointer;
        background: rgba(30,30,30,.55); color: #fff; font-size: 18px; opacity: .35; transition: opacity .2s; }
      .pill:hover, .pill:focus { opacity: 1; }
      .panel { display: none; width: 300px; padding: 12px; border-radius: 12px;
        background: rgba(20,20,20,.92); color: #eee; box-shadow: 0 6px 24px rgba(0,0,0,.4); }
      .open .panel { display: block; } .open .pill { display: none; }
      .now { color: #aaa; font-size: 12px; margin-bottom: 8px; }
      .now b { font-weight: 700; color: #fff; }
      button.act { display: block; width: 100%; margin-top: 6px; padding: 10px; border: 0; border-radius: 8px;
        cursor: pointer; background: #3b3b3b; color: #fff; text-align: left; }
      button.main { background: #2563eb; }
      .msg { margin-top: 8px; font-size: 12px; color: #fbbf24; }
    </style>
    <div class="wrap">
      <button class="pill" title="Đổi chế độ màn hình (Ctrl+Alt+M)" aria-label="Đổi chế độ màn hình">⇄</button>
      <div class="panel" role="dialog" aria-label="Đổi chế độ màn hình">
        <div class="now">Đang chạy: <b class="cur">…</b></div>
        <div class="targets"></div>
        <button class="act settings">Cài đặt</button>
        <button class="act restart">Mở lại trình duyệt</button>
        <button class="act close">Đóng</button>
        <div class="msg" hidden></div>
      </div>
    </div>`;
  const $ = (s) => root.querySelector(s);
  const wrap = $('.wrap');
  const msg = $('.msg');
  let timer;

  const send = (action) => new Promise((ok) => chrome.runtime.sendMessage({ action }, (r) => ok(r || {})));
  const close = () => { wrap.classList.remove('open'); msg.hidden = true; clearTimeout(timer); };
  const say = (text) => { msg.textContent = text; msg.hidden = false; };

  const openPanel = async () => {
    wrap.classList.add('open');
    clearTimeout(timer);
    timer = setTimeout(close, 8000);
    const r = await send('mode');
    if (r.error || !r.mode) {
      $('.cur').textContent = 'không rõ';
      say('Không liên lạc được dịch vụ điều khiển trên máy.');
      return;
    }
    $('.cur').textContent = LABEL[r.mode] || r.mode;
    const targets = $('.targets');
    targets.textContent = '';
    // Kho việc là màn chính: nút "Chuyển sang Kho việc" luôn đứng đầu.
    const order = (m) => (m === 'full' ? 0 : 1);
    for (const m of (r.modes || ['full', 'tv']).filter((x) => x !== r.mode).sort((a, b) => order(a) - order(b))) {
      const b = document.createElement('button');
      b.className = 'act main';
      b.textContent = `Chuyển sang ${LABEL[m] || m}`;
      b.addEventListener('click', async () => {
        const res = await send(`mode/${m}`);
        say(res.ok ? 'Đang chuyển, màn hình sẽ đổi trong vài giây…' : res.error ? 'Không chuyển được.' : 'Vừa chuyển xong, chờ vài giây.');
      });
      targets.appendChild(b);
    }
  };
  $('.pill').addEventListener('click', openPanel);
  $('.settings').addEventListener('click', () => {
    send('openSettings');
    close();
  });
  $('.restart').addEventListener('click', async () => {
    const r = await send('restart');
    say(r.ok ? 'Đang mở lại trình duyệt…' : 'Không mở lại được.');
  });
  $('.close').addEventListener('click', close);

  // Tiện ích luôn chạy (để chống lưu ảnh); SHOW_SWITCH_BUTTON="no" thì chỉ ẩn nút.
  send('settings').then((s) => {
    if (s.switch_button === false) return;
    document.documentElement.appendChild(host);
    // Trang Trình chiếu (http://127.0.0.1:<cổng>) nhờ mở bảng này qua postMessage; trang Smilelog không đổi gì.
    // Nút bị ẩn thì không báo sẵn sàng: trang Trình chiếu tự hiện gợi ý Ctrl+Alt+M.
    if (location.protocol === 'http:' && location.hostname === '127.0.0.1') {
      window.addEventListener('message', (e) => {
        if (e.origin === location.origin && e.source === window && e.data && e.data.type === 'smilelog-tv:open-switch-panel') openPanel();
      });
      window.postMessage({ type: 'smilelog-tv:switch-panel-ready' }, location.origin);
    }
  });
});
