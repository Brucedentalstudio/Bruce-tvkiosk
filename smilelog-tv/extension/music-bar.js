// Tab Nghe nhạc đang ở trang nhạc (YouTube, Zing MP3...): kiosk không có thanh địa chỉ, nút Back. Hiện nút ⇄ đổi chế độ
// và hai nút nhỏ cạnh nó: về trang chọn nhạc, quay lại trang trước. Tab khác thì không làm gì.
(() => {
  if (window.top !== window || document.getElementById('smilelog-tv-music-bar')) return;
  chrome.runtime.sendMessage({ action: 'isMusicTab' }, (r) => {
    if (chrome.runtime.lastError || !r || !r.music) return;
    window.smilelogTvSwitch();
    const host = document.createElement('div');
    host.id = 'smilelog-tv-music-bar';
    host.style.cssText = 'position:fixed;left:56px;bottom:12px;z-index:2147483647';
    const root = host.attachShadow({ mode: 'closed' });
    root.innerHTML = `
      <style>
        :host { all: initial; }
        div { display: flex; gap: 8px; }
        button { all: initial; cursor: pointer; height: 36px; padding: 0 14px; border-radius: 18px;
          background: rgba(30,30,30,.55); color: #fff; font: 500 14px/36px system-ui, "DejaVu Sans", sans-serif;
          opacity: .35; transition: opacity .2s; }
        button:hover, button:focus { opacity: 1; }
      </style>
      <div>
        <button class="home" title="Về trang chọn nhạc">♫ Trang nhạc</button>
        <button class="back" title="Quay lại trang trước">← Quay lại</button>
      </div>`;
    root.querySelector('.home').addEventListener('click', () => chrome.runtime.sendMessage({ action: 'musicHome' }));
    root.querySelector('.back').addEventListener('click', () => history.back());
    document.documentElement.appendChild(host);
  });
})();
