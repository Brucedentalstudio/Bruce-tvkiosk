// Trang chọn nhạc (tab Nghe nhạc). Mở trang nhạc ngay trong tab này: tab này là tab giữ nhạc khi đổi màn.
chrome.runtime.sendMessage({ action: 'musicTab' });
window.smilelogTvSwitch();

// Chữ có dấu chấm, không dấu cách (zingmp3.vn, https://...) là địa chỉ trang; còn lại tìm trên YouTube.
function target(text) {
  const t = text.trim();
  if (!t) return '';
  if (/^https?:\/\//i.test(t)) return t;
  if (!/\s/.test(t) && /^[\w-]+(\.[\w-]+)+([/?#:].*)?$/.test(t)) return `https://${t}`;
  return `https://www.youtube.com/results?search_query=${encodeURIComponent(t)}`;
}

document.getElementById('go').addEventListener('submit', (e) => {
  e.preventDefault();
  const url = target(document.getElementById('q').value);
  if (url) location.href = url;
});
document.getElementById('q').focus();
