// Nhận lệnh từ nút nổi (content.js) và chuyển cho smilelog-tv-control trên chính máy này.
// Token nằm trong token.json của tiện ích: trang web không đọc được, nên chỉ nút này gọi được.
const BASE = 'http://127.0.0.1:9333';
// settings: giá trị chống lưu ảnh và xoay bước Kho việc, dịch vụ đã kiểm tra từ /etc/smilelog-tv.conf.
const ACTIONS = { mode: 'GET', settings: 'GET', toggle: 'POST', restart: 'POST', notify: 'POST', pendingNotifs: 'GET' };
const token = fetch(chrome.runtime.getURL('token.json')).then((r) => r.json()).then((j) => j.token);
const MUSIC_PAGE = chrome.runtime.getURL('music.html');
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));

async function call(action, method, body) {
  const init = { method, headers: { 'X-Smilelog-Token': await token } };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const res = await fetch(`${BASE}/${action}`, init);
  return res.json();
}

// Trang Cài đặt: kiosk không có thanh tab nên đã mở thì chỉ đưa lên trước, không mở thêm.
async function openSettings() {
  const url = chrome.runtime.getURL('settings.html');
  const open = await chrome.runtime.getContexts({ contextTypes: ['TAB'], documentUrls: [url] });
  if (open.length) await chrome.tabs.update(open[0].tabId, { active: true });
  else await chrome.tabs.create({ url });
}

// Tab Nghe nhạc: music.html báo id tab của nó khi mở. Id giữ nguyên khi tab đi sang YouTube, Zing MP3...
// Lưu trong storage.session (còn khi service worker ngủ dậy, mất khi trình duyệt mở lại: lúc đó nhạc cũng đã tắt).
const musicTab = () => chrome.storage.session.get('musicTab').then((r) => r.musicTab);
chrome.tabs.onRemoved.addListener(async (id) => {
  if (id !== (await musicTab())) return;
  await chrome.storage.session.remove('musicTab');
  pushMusicState();
});

// Trình duyệt mở thẳng vào Nghe nhạc: smilelog-tv mở about:blank (trang tiện ích ở dòng lệnh bị Chromium chặn vì
// tiện ích chưa nạp xong). Service worker chạy lên thì đưa tab đó sang music.html. Trang music.html bị chặn còn sót
// (bản cũ, hoặc mở trước khi tiện ích nạp xong) thì mở lại. Chỉ làm khi chế độ là music và chưa có tab nhạc.
// Lúc trình duyệt vừa mở, tab hoặc dịch vụ điều khiển có thể chưa có: thử lại mỗi giây trong 15 giây.
async function openMusicAtStart() {
  for (let i = 0; i < 15; i++, await sleep(1000)) {
    if ((await musicTab()) !== undefined) return;
    const r = await call('mode', 'GET').catch(() => ({}));
    if (r.mode && r.mode !== 'music') return;
    if (r.mode !== 'music') continue;
    const tabs = await chrome.tabs.query({});
    const blank = tabs.find((t) => ['about:blank', ''].includes(t.url || t.pendingUrl || '') ||
      ((t.url || '').startsWith(MUSIC_PAGE) && t.title !== 'Nghe nhạc' && t.status === 'complete'));
    if (!blank) continue;
    await chrome.tabs.update(blank.id, { url: MUSIC_PAGE, active: true });
    return;
  }
}
openMusicAtStart().catch(() => {});

// Thẻ "Đang phát nhạc nền" (music-card.js) trên các tab khác: trạng thái tab nhạc, báo lại mỗi khi đổi
// (bắt đầu/ngừng phát, tắt tiếng, đổi bài). Cần quyền "tabs" để đọc tên bài (tiêu đề tab YouTube, Zing MP3...).
async function musicState() {
  const id = await musicTab();
  if (id === undefined) return null;
  try {
    const t = await chrome.tabs.get(id);
    return { audible: !!t.audible, muted: !!(t.mutedInfo && t.mutedInfo.muted), title: t.title || '', ducking };
  } catch (e) {
    return null;
  }
}
async function pushMusicState() {
  const [state, id, tabs] = await Promise.all([musicState(), musicTab(), chrome.tabs.query({})]);
  for (const t of tabs) {
    if (t.id !== id) chrome.tabs.sendMessage(t.id, { action: 'musicState', state }).catch(() => {}); // tab không có thẻ
  }
}
chrome.tabs.onUpdated.addListener(async (id, change) => {
  if (!('audible' in change || 'mutedInfo' in change || 'title' in change)) return;
  if (id === (await musicTab())) pushMusicState();
});

// Đang đọc thông báo: tắt tiếng tab nhạc cho nghe rõ, đọc xong bật lại. Người dùng tự tắt tiếng thì để nguyên,
// kể cả khi họ bấm tắt/bật tiếng trên thẻ nhạc giữa lúc đang đọc (userTouched).
let ducking = false;
let userTouched = false;
async function duckMusic() {
  const id = await musicTab();
  if (ducking || id === undefined) return;
  try {
    const tab = await chrome.tabs.get(id);
    if (!tab.audible || (tab.mutedInfo && tab.mutedInfo.muted)) return;
  } catch (e) {
    return;
  }
  ducking = true;
  userTouched = false;
  try {
    await chrome.tabs.update(id, { muted: true });
    const end = Date.now() + 180000;
    while (Date.now() < end) {
      await sleep(1000);
      await chrome.tabs.get(id); // gọi API của tiện ích để service worker không ngủ giữa chừng; tab đóng thì dừng
      const r = await call('speaking', 'GET').catch(() => ({}));
      if (!r.speaking) break;
    }
  } catch (e) {
    /* tab nhạc đã đóng */
  } finally {
    ducking = false;
    if (userTouched) pushMusicState(); // bỏ dòng "đang đọc thông báo" trên thẻ, giữ tiếng như người dùng chọn
    else chrome.tabs.update(id, { muted: false }).catch(() => {});
  }
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const tabId = sender.tab && sender.tab.id;
  if (msg && msg.action === 'openSettings') {
    openSettings();
    return false;
  }
  if (msg && msg.action === 'musicTab') {
    // Chỉ chính trang music.html của tiện ích được tự nhận là tab nhạc.
    if (tabId !== undefined && (sender.url || '').startsWith(MUSIC_PAGE)) chrome.storage.session.set({ musicTab: tabId });
    return false;
  }
  if (msg && msg.action === 'isMusicTab') {
    musicTab().then((id) => reply({ music: tabId !== undefined && tabId === id }));
    return true;
  }
  if (msg && msg.action === 'musicHome') {
    musicTab().then((id) => { if (tabId !== undefined && tabId === id) chrome.tabs.update(tabId, { url: MUSIC_PAGE }); });
    return false;
  }
  // Thẻ nhạc nền trên các tab khác: hỏi trạng thái, tắt/bật tiếng, tắt nhạc (đóng tab nhạc).
  if (msg && msg.action === 'musicNow') {
    Promise.all([musicTab(), musicState()]).then(([id, state]) => reply({ state: tabId === id ? null : state }));
    return true;
  }
  if (msg && msg.action === 'musicMute') {
    musicTab().then((id) => {
      if (id === undefined || tabId === id) return;
      if (ducking) userTouched = true;
      chrome.tabs.update(id, { muted: !!msg.muted }).catch(() => {});
    });
    return false;
  }
  if (msg && msg.action === 'musicStop') {
    musicTab().then((id) => { if (id !== undefined && tabId !== id) chrome.tabs.remove(id).catch(() => {}); });
    return false;
  }
  // Tab mở thêm (ví dụ "Xem 3D"): kiosk không có thanh tab, nên tabs.js hỏi có cần nút Đóng không.
  if (msg && msg.action === 'tabCount') {
    // Không tính trang Cài đặt (có nút Đóng riêng) và tab nhạc nằm sau: kẻo trang Smilelog hiện nút đóng chính nó.
    // Tab nhạc không bao giờ có nút Đóng; tab mở ra từ tab nhạc thì luôn có, để quay về được tab nhạc.
    Promise.all([chrome.tabs.query({}), chrome.runtime.getContexts({ contextTypes: ['TAB'] }), musicTab()])
      .then(([tabs, own, music]) => {
        if (music !== undefined && tabId === music) return reply({ count: 0 });
        if (music !== undefined && sender.tab.openerTabId === music) return reply({ count: 2 });
        const skip = new Set(own.map((c) => c.tabId));
        if (music !== undefined) skip.add(music);
        reply({ count: tabs.filter((t) => !skip.has(t.id)).length });
      });
    return true;
  }
  if (msg && msg.action === 'closeTab' && sender.tab) {
    chrome.tabs.remove(sender.tab.id);
    return false;
  }
  const method = msg && /^mode\/(tv|full|training|media|music)$/.test(msg.action) ? 'POST' : ACTIONS[msg && msg.action];
  if (!method) return false;
  (async () => {
    try {
      const r = await call(msg.action, method, msg.action === 'notify' ? { items: msg.items || [] } : undefined);
      reply(r);
      if (msg.action === 'notify' && r && r.accepted > 0) duckMusic();
    } catch (e) {
      reply({ error: String(e) });
    }
  })();
  return true;
});
