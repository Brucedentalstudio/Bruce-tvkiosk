// Nhận lệnh từ nút nổi (content.js) và chuyển cho smilelog-tv-control trên chính máy này.
// Token nằm trong token.json của tiện ích: trang web không đọc được, nên chỉ nút này gọi được.
const BASE = 'http://127.0.0.1:9333';
// settings: giá trị chống lưu ảnh và xoay bước Kho việc, dịch vụ đã kiểm tra từ /etc/smilelog-tv.conf.
const ACTIONS = { mode: 'GET', settings: 'GET', toggle: 'POST', restart: 'POST', notify: 'POST', pendingNotifs: 'GET' };
const token = fetch(chrome.runtime.getURL('token.json')).then((r) => r.json()).then((j) => j.token);

// Trang Cài đặt: kiosk không có thanh tab nên đã mở thì chỉ đưa lên trước, không mở thêm.
async function openSettings() {
  const url = chrome.runtime.getURL('settings.html');
  const open = await chrome.runtime.getContexts({ contextTypes: ['TAB'], documentUrls: [url] });
  if (open.length) await chrome.tabs.update(open[0].tabId, { active: true });
  else await chrome.tabs.create({ url });
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg && msg.action === 'openSettings') {
    openSettings();
    return false;
  }
  // Tab mở thêm (ví dụ "Xem 3D"): kiosk không có thanh tab, nên tabs.js hỏi có cần nút Đóng không.
  if (msg && msg.action === 'tabCount') {
    // Không tính trang Cài đặt (có nút Đóng riêng): kẻo trang Smilelog hiện nút đóng chính nó.
    Promise.all([chrome.tabs.query({}), chrome.runtime.getContexts({ contextTypes: ['TAB'] })])
      .then(([tabs, own]) => reply({ count: tabs.length - own.length }));
    return true;
  }
  if (msg && msg.action === 'closeTab' && sender.tab) {
    chrome.tabs.remove(sender.tab.id);
    return false;
  }
  const method = msg && /^mode\/(tv|full|training|media)$/.test(msg.action) ? 'POST' : ACTIONS[msg && msg.action];
  if (!method) return false;
  (async () => {
    try {
      const init = { method, headers: { 'X-Smilelog-Token': await token } };
      if (msg.action === 'notify') {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify({ items: msg.items || [] });
      }
      const res = await fetch(`${BASE}/${msg.action}`, init);
      reply(await res.json());
    } catch (e) {
      reply({ error: String(e) });
    }
  })();
  return true;
});
