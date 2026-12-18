// Thẻ góc dưới bên phải khi tab Nghe nhạc đang phát nền và màn đang xem là màn khác (Kho việc, Màn TV, Trình chiếu).
// Thẻ thu gọn chỉ có tên bài, mờ đi khi không dùng; bấm vào thì mở bảng: tắt/bật tiếng, mở màn Nghe nhạc, tắt nhạc.
// Nằm dưới lớp màn chờ và lớp làm tối của content.js (chống lưu ảnh), và tự dời vài điểm ảnh mỗi phút.
(() => {
  if (window.top !== window || document.getElementById('smilelog-tv-music-card')) return;
  const Z = 2147483644; // dưới màn chờ (2147483646) và lớp làm tối (2147483645)
  const HIDE_MS = 10000; // nhạc ngừng 10 giây (hết bài, tạm dừng) mới ẩn: không chớp giữa hai bài
  let state = null;
  let host = null;
  let root = null;
  let hideTimer;
  let closeTimer;
  let drift;

  const send = (msg) => new Promise((ok) => {
    try {
      chrome.runtime.sendMessage(msg, (r) => ok((!chrome.runtime.lastError && r) || {}));
    } catch (e) {
      ok({}); // tiện ích vừa nạp lại: trang này hết liên lạc, bỏ qua
    }
  });
  // "(3) Tên bài - YouTube" -> "Tên bài"
  const SITE = /\s+[-|–·]\s+(YouTube Music|YouTube|Zing MP3|NhacCuaTui|Spotify|SoundCloud)\s*$/i;
  const clean = (t) => (t || '').replace(/^\(\d+\)\s*/, '').replace(SITE, '').trim() || 'Nhạc nền';

  function build() {
    host = document.createElement('div');
    host.id = 'smilelog-tv-music-card';
    host.style.cssText = `position:fixed;right:12px;bottom:12px;z-index:${Z}`;
    root = host.attachShadow({ mode: 'closed' });
    root.innerHTML = `
      <style>
        :host { all: initial; }
        * { box-sizing: border-box; font: 500 14px/1.3 system-ui, "DejaVu Sans", sans-serif; }
        .chip { all: unset; display: flex; align-items: center; gap: 8px; max-width: 320px; height: 36px; padding: 0 14px;
          border-radius: 18px; cursor: pointer; background: rgba(30,30,30,.55); color: #fff; opacity: .35; transition: opacity .2s; }
        .chip:hover, .chip:focus { opacity: 1; }
        .chip .t { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
        .eq { display: inline-flex; align-items: flex-end; gap: 2px; height: 14px; flex: none; }
        .eq i { width: 3px; height: 100%; background: #4ade80; animation: eq 1s ease-in-out infinite; }
        .eq i:nth-child(2) { animation-delay: -.4s; } .eq i:nth-child(3) { animation-delay: -.7s; }
        @keyframes eq { 0%, 100% { transform: scaleY(.3); } 50% { transform: scaleY(1); } }
        .eq i { transform-origin: bottom; }
        .muted .eq i { animation: none; transform: scaleY(.3); background: #9ca3af; }
        .panel { display: none; width: 300px; padding: 12px; border-radius: 12px;
          background: rgba(20,20,20,.92); color: #eee; box-shadow: 0 6px 24px rgba(0,0,0,.4); }
        .open .panel { display: block; } .open .chip { display: none; }
        .head { color: #aaa; font-size: 12px; }
        .title { color: #fff; font-weight: 700; margin: 2px 0 6px; overflow-wrap: anywhere; }
        .note { color: #fbbf24; font-size: 12px; margin-bottom: 4px; }
        button.act { display: block; width: 100%; margin-top: 6px; padding: 10px; border: 0; border-radius: 8px;
          cursor: pointer; background: #3b3b3b; color: #fff; text-align: left; }
        button.main { background: #2563eb; }
        button.stop { background: #7f1d1d; }
        .msg { margin-top: 8px; font-size: 12px; color: #fbbf24; }
      </style>
      <div class="wrap">
        <button class="chip" title="Nhạc đang phát nền: bấm để tắt tiếng, mở hoặc tắt nhạc">
          <span class="eq"><i></i><i></i><i></i></span><span class="t"></span>
        </button>
        <div class="panel" role="dialog" aria-label="Nhạc nền">
          <div class="head">Đang phát nhạc nền</div>
          <div class="title"></div>
          <div class="note" hidden>Đang tạm tắt tiếng để đọc thông báo.</div>
          <button class="act mute"></button>
          <button class="act main open-music">Mở màn Nghe nhạc</button>
          <button class="act stop">Tắt nhạc</button>
          <button class="act close">Đóng</button>
          <div class="msg" hidden></div>
        </div>
      </div>`;
    const $ = (s) => root.querySelector(s);
    const wrap = $('.wrap');
    const msg = $('.msg');
    const say = (text) => { msg.textContent = text; msg.hidden = false; };
    const close = () => { wrap.classList.remove('open'); msg.hidden = true; clearTimeout(closeTimer); };
    const keepOpen = () => { clearTimeout(closeTimer); closeTimer = setTimeout(close, 8000); };
    host.closePanel = close;
    $('.chip').addEventListener('click', () => { wrap.classList.add('open'); keepOpen(); });
    $('.close').addEventListener('click', close);
    $('.mute').addEventListener('click', () => { keepOpen(); send({ action: 'musicMute', muted: !(state && state.muted) }); });
    $('.open-music').addEventListener('click', async () => {
      keepOpen();
      const r = await send({ action: 'mode/music' });
      say(r.ok ? 'Đang chuyển, màn hình sẽ đổi trong vài giây…' : r.error ? 'Không chuyển được.' : 'Vừa chuyển xong, chờ vài giây.');
    });
    // Bấm "Tắt nhạc" hai lần: lần đầu chỉ hỏi lại, kẻo chạm nhầm mất bài đang nghe.
    let armed = 0;
    $('.stop').addEventListener('click', () => {
      keepOpen();
      if (Date.now() - armed > 5000) {
        armed = Date.now();
        say('Bấm "Tắt nhạc" lần nữa để đóng trang nhạc.');
        return;
      }
      armed = 0;
      send({ action: 'musicStop' });
      close();
    });
    document.documentElement.appendChild(host);
    // Chống lưu ảnh: thẻ đứng yên cả ngày trên TV, nên mỗi phút dời một chút trong ô 16 điểm ảnh.
    drift = setInterval(() => {
      host.style.right = `${12 + Math.round(Math.random() * 16)}px`;
      host.style.bottom = `${12 + Math.round(Math.random() * 16)}px`;
    }, 60000);
  }

  function remove() {
    clearInterval(drift);
    clearTimeout(closeTimer);
    if (host) host.remove();
    host = null;
    root = null;
  }

  function render(s) {
    state = s;
    if (!s || !s.audible) {
      // Tab nhạc đóng thì ẩn ngay; nhạc chỉ ngừng thì chờ chút, có thể chỉ là chuyển bài.
      clearTimeout(hideTimer);
      if (!s) remove();
      else if (host) hideTimer = setTimeout(remove, HIDE_MS);
      return;
    }
    clearTimeout(hideTimer);
    if (!host) build();
    const title = clean(s.title);
    root.querySelector('.wrap').classList.toggle('muted', !!s.muted);
    root.querySelector('.chip .t').textContent = s.muted ? `Đã tắt tiếng · ${title}` : title;
    root.querySelector('.title').textContent = title;
    root.querySelector('.note').hidden = !s.ducking;
    root.querySelector('.mute').textContent = s.muted ? '🔊 Bật tiếng' : '🔇 Tắt tiếng';
  }

  chrome.runtime.onMessage.addListener((m) => {
    if (m && m.action === 'musicState') render(m.state);
    return false;
  });
  send({ action: 'musicNow' }).then((r) => render(r.state || null));
})();
