// Trang Cài đặt của kiosk: trang của tiện ích (trang web không mở được), nói chuyện thẳng với
// smilelog-tv-control trên máy bằng token của tiện ích, kèm mã PIN nếu đã đặt.
(() => {
  const BASE = 'http://127.0.0.1:9333';
  const IDLE_CLOSE_MS = 180000; // bỏ đó 3 phút thì đóng, thay đổi chưa lưu bị bỏ
  const MODE_LABEL = { full: 'Kho việc', tv: 'Màn TV sản xuất', training: 'Đào tạo', media: 'Trình chiếu', music: 'Nghe nhạc' };
  const SAMPLE_DEFAULT = { quiet: ['22:00', '06:30'], dim: ['22:00', '05:00'] };
  const BT_PREFIX = 'bluealsa:'; // cổng phát là loa Bluetooth
  const BT_ERRORS = {
    busy: 'Đang chạy lệnh Bluetooth khác, thử lại sau.',
    off: 'Bluetooth chưa chạy.',
    pair: 'Không ghép đôi được: để loa ở chế độ ghép đôi rồi tìm lại.',
    connect: 'Đã ghép đôi nhưng chưa kết nối được loa.',
  };

  const $ = (id) => document.getElementById(id);
  const token = fetch(chrome.runtime.getURL('token.json')).then((r) => r.json()).then((j) => j.token);
  let pin = '';
  let server = null; // trả lời gần nhất của /config
  let draft = {}; // giá trị đang chỉnh (chuỗi, như trong file cấu hình)
  let mode = '';
  let pinWanted = false;
  let pinEditing = false;
  let closeAsked = false;
  let lastInput = Date.now();
  let btFound = []; // loa thấy ở lần tìm gần nhất
  let btBusy = false;
  let forgetAsk = ''; // loa đang hỏi lại trước khi quên

  async function api(method, path, body) {
    const headers = { 'X-Smilelog-Token': await token };
    if (pin) headers['X-Smilelog-Pin'] = pin;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    try {
      const res = await fetch(`${BASE}/${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
      return { status: res.status, ...(await res.json()) };
    } catch (e) {
      return { status: 0 };
    }
  }

  async function closePage() {
    const tab = await chrome.tabs.getCurrent();
    if (tab) await chrome.tabs.remove(tab.id);
    else window.close();
  }

  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const say = (id, text, bad) => {
    $(id).textContent = text;
    $(id).classList.toggle('bad', !!bad);
  };

  // ---- Thay đổi chưa lưu ----
  const changes = () => Object.fromEntries(Object.entries(draft).filter(([k, v]) => v !== server.values[k]));
  const pinChange = () => {
    if (!server) return false;
    if (server.pin_set && !pinWanted) return true; // bỏ PIN
    return pinWanted && (!server.pin_set || pinEditing);
  };
  const dirty = () => !!server && (Object.keys(changes()).length > 0 || mode !== server.mode || pinChange());

  function set(values) {
    Object.assign(draft, values);
    touched();
  }
  function touched() {
    closeAsked = false;
    $('close').textContent = 'Đóng';
    say('sound-msg', '');
    say('voice-msg', '');
    render();
  }

  function adopt(config) {
    server = config;
    draft = { ...config.values };
    mode = config.mode;
    pinWanted = config.pin_set;
    pinEditing = false;
    $('pin-new').value = '';
    $('pin-again').value = '';
  }

  // ---- Vẽ ----
  function segment(id, options, current, pick) {
    const box = $(id);
    // Vẽ lại tại chỗ để không mất tiêu điểm bàn phím khi trạng thái làm mới.
    if (box.dataset.keys !== options.map(([k]) => k).join('|')) {
      box.textContent = '';
      box.dataset.keys = options.map(([k]) => k).join('|');
      for (const [key] of options) {
        const b = el('button');
        b.type = 'button';
        b.dataset.key = key;
        box.appendChild(b);
      }
    }
    options.forEach(([key, label, detail], i) => {
      const b = box.children[i];
      if (detail === undefined) b.textContent = label;
      else b.replaceChildren(el('span', label), el('span', detail));
      b.setAttribute('aria-pressed', String(key === current));
      b.onclick = () => pick(key);
    });
  }

  function select(id, options, current) {
    const box = $(id);
    const list = options.some(([v]) => v === current) ? options : [...options, [current, current]];
    const keys = list.map(([v, t]) => `${v}=${t}`).join('|');
    if (box.dataset.keys !== keys) {
      box.textContent = '';
      box.dataset.keys = keys;
      for (const [value, text] of list) {
        const o = el('option', text);
        o.value = value;
        box.appendChild(o);
      }
    }
    box.value = current;
  }

  const seconds = (list, current) => list.map((v) => [v, `${v} giây`]).concat(
    list.includes(current) || !current || current === '0' ? [] : [[current, `${current} giây`]]);
  const toggle = (id, on) => $(id).setAttribute('aria-checked', String(on));
  const isOn = (n) => Number(n) > 0;
  const rangeOn = (from, to) => !!from && !!to && from !== to;

  function outputRows() {
    const rows = server.outputs.map((o) => {
      if (o.hdmi) {
        const name = o.connected ? `${o.name} · ${o.label}` : o.name;
        return [o.id, name, o.connected ? 'Đang nối màn hình' : 'Không có màn hình'];
      }
      const analog = /analog/i.test(o.name);
      return [o.id, analog ? 'Giắc tai nghe 3.5 mm' : o.card_name, o.name];
    });
    rows.unshift(['', 'Mặc định của máy', 'Hệ điều hành tự chọn']);
    for (const d of server.bluetooth.devices) {
      rows.push([d.id, d.name, d.connected ? 'Bluetooth · đã kết nối' : 'Bluetooth · chưa kết nối']);
    }
    const current = draft.NOTIFY_AUDIO_DEVICE;
    if (!rows.some(([id]) => id === current)) {
      const name = current.startsWith(BT_PREFIX) ? 'Loa Bluetooth' : current;
      rows.push([current, name, 'Đang đặt trong cấu hình, hiện không thấy']);
    }
    return rows;
  }

  // ---- Loa Bluetooth ----
  function btButton(label, handler, cls) {
    const b = el('button', label);
    b.type = 'button';
    if (cls) b.className = cls;
    b.disabled = btBusy;
    b.addEventListener('click', handler);
    return b;
  }

  // Chỉ vẽ lại khi danh sách đổi, để không mất tiêu điểm bàn phím mỗi lần làm mới.
  function btList(id, items, buttons) {
    const box = $(id);
    const key = JSON.stringify([items, btBusy, forgetAsk]);
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    box.replaceChildren(...items.map((d) => {
      const row = el('div');
      row.className = 'bt-row';
      const name = el('span', d.name);
      name.className = 'grow label';
      row.append(name, ...buttons(d));
      return row;
    }));
  }

  function renderBluetooth() {
    const b = server.bluetooth;
    $('bt-box').hidden = !b.adapter;
    if (!b.adapter) return;
    const want = draft.NOTIFY_BLUETOOTH === 'yes';
    const saved = server.values.NOTIFY_BLUETOOTH === 'yes';
    const ready = b.installed && b.running;
    toggle('bt', want);
    let text = '';
    let bad = false;
    if (want && !saved) text = 'Bấm Lưu để cài và bật Bluetooth.';
    else if (want && !ready && b.installing) text = 'Đang cài Bluetooth ở nền, chờ một lát…';
    else if (want && !ready) [text, bad] = ['Bluetooth chưa chạy được. Kiểm tra mạng rồi bấm Cài lại.', true];
    $('bt-status').textContent = text;
    $('bt-status').hidden = !text;
    $('bt-status').className = `status${bad ? ' bad' : ''}`;
    $('bt-install').hidden = !(want && saved && !ready && !b.installing);
    $('bt-manage').hidden = !(want && saved && ready);
    $('bt-scan').disabled = btBusy;
    btList('bt-paired', b.devices, (d) => [
      el('span', d.connected ? 'Đã kết nối' : 'Chưa kết nối'),
      ...(d.connected ? [] : [btButton('Kết nối', () => btConnect(d))]),
      btButton(forgetAsk === d.mac ? 'Bấm lần nữa để quên' : 'Quên', () => btForget(d), 'danger'),
    ]);
    btList('bt-found', btFound, (d) => [btButton('Ghép đôi', () => btPair(d), 'outline')]);
  }

  async function btCall(path, body, waiting) {
    btBusy = true;
    say('bt-msg', waiting);
    render();
    const r = await api('POST', path, body);
    btBusy = false;
    if (r.status === 403) {
      showLock(r.state);
      return null;
    }
    say('bt-msg', r.ok ? '' : BT_ERRORS[r.error] || 'Chưa làm được: bật loa, để gần máy rồi thử lại.', !r.ok);
    await load(true);
    return r;
  }

  async function btScan() {
    btFound = [];
    const r = await btCall('bt-scan', {}, 'Đang tìm loa (khoảng 15 giây)…');
    if (!r || !r.ok) return;
    btFound = r.found;
    say('bt-msg', r.found.length ? '' : 'Không thấy loa nào. Bật chế độ ghép đôi trên loa rồi tìm lại.', !r.found.length);
    render();
  }

  async function btPair(d) {
    const r = await btCall('bt-pair', { mac: d.mac }, 'Đang ghép đôi và kết nối (tới 1 phút)…');
    if (!r || !(r.ok || r.error === 'connect')) return;
    btFound = btFound.filter((x) => x.mac !== d.mac);
    set({ NOTIFY_AUDIO_DEVICE: r.id });
    say('bt-msg', r.ok ? 'Đã kết nối. Bấm Lưu để đọc thông báo qua loa này.'
      : 'Đã ghép đôi nhưng chưa kết nối được loa. Bật lại loa rồi bấm Kết nối.', !r.ok);
  }

  async function btConnect(d) {
    const r = await btCall('bt-connect', { mac: d.mac }, 'Đang kết nối…');
    if (r && r.ok) say('bt-msg', 'Đã kết nối.');
  }

  async function btForget(d) {
    if (forgetAsk !== d.mac) {
      forgetAsk = d.mac;
      render();
      return;
    }
    forgetAsk = '';
    const r = await btCall('bt-forget', { mac: d.mac }, 'Đang quên loa…');
    if (!r || !r.ok) return;
    server.values.NOTIFY_AUDIO_DEVICE = r.device; // máy đã đổi cổng phát nếu quên đúng loa đang dùng
    if (draft.NOTIFY_AUDIO_DEVICE === d.id) set({ NOTIFY_AUDIO_DEVICE: r.device });
    else render();
    say('bt-msg', 'Đã quên loa.');
  }

  function renderVieneu() {
    const v = server.vieneu;
    const engine = draft.NOTIFY_ENGINE;
    const meanwhile = engine === 'vieneu' ? 'chưa đọc được' : 'đang đọc bằng Piper';
    let kind = '';
    let text;
    if (v.installing) text = `VieNeu: đang cài ở nền (lần đầu tải 1 đến 2 GB), ${meanwhile}`;
    else if (v.state === 'ready') [kind, text] = ['good', `VieNeu: sẵn sàng (model ${v.model === 'turbo' ? 'Turbo' : 'Nano'})`];
    else if (v.state === 'loading') text = `VieNeu: đang nạp model, ${meanwhile}`;
    else if (!v.installed) [kind, text] = ['bad', `VieNeu: chưa cài trên máy, ${meanwhile}`];
    else if (v.state === 'error') [kind, text] = ['bad', `VieNeu: lỗi khi nạp model, ${meanwhile}`];
    else text = `VieNeu: dịch vụ chưa chạy, ${meanwhile}`;
    $('vieneu-status').textContent = text;
    $('vieneu-status').className = `status ${kind}`;
    // Cài và chạy theo cấu hình ĐÃ LƯU: chỉ mời bấm cài khi đã bật đọc thông báo.
    $('install-voices').hidden = v.installing || v.state === 'ready' || v.state === 'loading' ||
      server.values.NOTIFY_ENABLED !== 'yes' || server.values.NOTIFY_ENGINE === 'piper';

    segment('model', [['nano', 'Nano · 24 kHz, nhanh'], ['turbo', 'Turbo · 48 kHz, hay hơn, chậm hơn']],
      draft.NOTIFY_VIENEU_MODEL, (k) => set({ NOTIFY_VIENEU_MODEL: k }));
    const sameModel = v.state === 'ready' && v.model === draft.NOTIFY_VIENEU_MODEL;
    const voices = sameModel ? v.voices.map(([label, id]) => [id, label.replace(/^⭐\s*/, '')]) : [];
    select('voice', [['', 'Giọng mặc định của model'], ...voices], draft.NOTIFY_VIENEU_VOICE);
    $('voice-hint').textContent = sameModel ? 'Danh sách giọng lấy từ model đang chạy.'
      : 'Danh sách giọng hiện ra khi model đang chọn đã nạp xong (đổi model thì bấm Lưu trước).';
  }

  function render() {
    if (!server) return;
    $('host').textContent = server.host;
    $('service').textContent = 'Dịch vụ điều khiển đang chạy';
    const changed = dirty();
    if (changed) say('save-state', 'Có thay đổi chưa lưu');
    else if ($('save-state').textContent === 'Có thay đổi chưa lưu') say('save-state', 'Chưa thay đổi');
    $('save').disabled = !changed;
    $('discard').disabled = !changed;

    // Âm thanh
    const device = draft.NOTIFY_AUDIO_DEVICE;
    segment('outputs', outputRows(), device, (k) => set({ NOTIFY_AUDIO_DEVICE: k }));
    const output = server.outputs.find((o) => o.id === device);
    const hdmi = !!output && output.hdmi && output.sound_on !== null;
    const hdmiOn = draft.NOTIFY_HDMI_SOUND !== 'no';
    $('hdmi-row').hidden = !hdmi;
    toggle('hdmi', hdmiOn);
    // Cấu hình đang lưu muốn có tiếng mà công tắc thật lại tắt (bị tắt ở nơi khác): báo và cho bật lại.
    const stuck = hdmi && hdmiOn && output.sound_on === false && device === server.values.NOTIFY_AUDIO_DEVICE &&
      server.values.NOTIFY_HDMI_SOUND !== 'no';
    $('hdmi-off').hidden = !(stuck || (hdmi && !hdmiOn));
    $('unmute-now').hidden = !stuck;
    $('volume').value = draft.NOTIFY_VOLUME || '100';
    $('volume-text').textContent = `${draft.NOTIFY_VOLUME || 100}%`;
    renderBluetooth();

    // Đọc thông báo
    toggle('notify', draft.NOTIFY_ENABLED === 'yes');
    segment('level', [['all', 'Tất cả'], ['warn', 'Cảnh báo trở lên'], ['alarm', 'Chỉ khẩn cấp']],
      draft.NOTIFY_LEVEL, (k) => set({ NOTIFY_LEVEL: k }));
    const quiet = rangeOn(draft.NOTIFY_QUIET_START, draft.NOTIFY_QUIET_END);
    toggle('quiet', quiet);
    $('quiet-times').hidden = !quiet;
    if (document.activeElement !== $('quiet-from')) $('quiet-from').value = draft.NOTIFY_QUIET_START;
    if (document.activeElement !== $('quiet-to')) $('quiet-to').value = draft.NOTIFY_QUIET_END;
    select('poll', seconds(['15', '30', '60'], draft.NOTIFY_POLL_SEC), draft.NOTIFY_POLL_SEC);
    select('show', seconds(['10', '15', '30'], draft.NOTIFY_SHOW_SEC), draft.NOTIFY_SHOW_SEC);

    // Giọng đọc
    const engine = draft.NOTIFY_ENGINE;
    segment('engine', [['auto', 'Tự động'], ['vieneu', 'VieNeu'], ['piper', 'Piper']], engine, (k) => set({ NOTIFY_ENGINE: k }));
    $('engine-help').textContent = {
      auto: 'Đọc bằng VieNeu khi sẵn sàng, lỗi hoặc đang nạp thì tự đọc bằng Piper.',
      vieneu: 'Chỉ dùng VieNeu. Giọng tự nhiên hơn, đọc được từ tiếng Anh, tốn RAM và CPU hơn.',
      piper: 'Chỉ dùng Piper, không nạp VieNeu. Nhẹ nhất.',
    }[engine] || '';
    $('vieneu-box').hidden = engine === 'piper';
    $('piper-only').hidden = engine !== 'piper';
    renderVieneu();

    // Màn hình
    // Kho việc là màn chính: luôn đứng đầu.
    const modes = [...server.modes].sort((a, b) => (b === 'full') - (a === 'full'));
    segment('mode', modes.map((m) => [m, MODE_LABEL[m] || m]), mode, (k) => { mode = k; touched(); });
    const saver = isOn(draft.BURNIN_SAVER_EVERY_MIN) && isOn(draft.BURNIN_SAVER_SEC);
    toggle('saver', saver);
    $('saver-hint').textContent = saver ? `${draft.BURNIN_SAVER_SEC} giây, mỗi ${draft.BURNIN_SAVER_EVERY_MIN} phút` : 'Đang tắt';
    const dim = rangeOn(draft.DIM_START, draft.DIM_END);
    toggle('dim', dim);
    $('dim-hint').textContent = dim ? `${draft.DIM_START} đến ${draft.DIM_END}` : 'Đang tắt';
    select('rotate', [['0', 'Tắt'], ...seconds(['30', '60'], draft.KHO_ROTATE_SEC)], draft.KHO_ROTATE_SEC || '0');

    // Máy
    const check = server.update_check_min ? `kiểm tra ${server.update_check_min} phút một lần` : 'chỉ cập nhật hằng đêm';
    $('version').textContent = `Bản đang chạy: ${server.version || 'không rõ'} · Tự cập nhật: nhánh ${server.update_branch}, ${check}`;
    $('update').disabled = server.updating;
    toggle('pin', pinWanted);
    $('pin-fields').hidden = !(pinWanted && (!server.pin_set || pinEditing));
    $('pin-change').hidden = !(pinWanted && server.pin_set && !pinEditing);
  }

  // ---- Nạp ----
  async function load(keepDraft) {
    const r = await api('GET', 'config');
    if (r.status === 403 && r.error === 'pin') return showLock(r.state);
    if (r.status !== 200) {
      $('service').textContent = 'Không liên lạc được dịch vụ điều khiển';
      return undefined;
    }
    $('lock').hidden = true;
    $('page').hidden = false;
    $('columns').hidden = false;
    if (keepDraft && server && dirty()) {
      const { values, mode: current, pin_set: hadPin } = server;
      server = { ...r, values, mode: current, pin_set: hadPin }; // chỉ làm mới trạng thái máy, giữ phần đang chỉnh
    } else {
      adopt(r);
    }
    render();
    return undefined;
  }

  function showLock(state) {
    $('page').hidden = true;
    $('lock').hidden = false;
    if (pin) say('lock-msg', state === 'locked' ? 'Sai quá nhiều lần, chờ 1 phút rồi thử lại.' : 'Sai mã PIN.', true);
    pin = '';
    $('lock-pin').value = '';
    $('lock-pin').focus();
  }

  // ---- Lưu và các lệnh ----
  async function save() {
    const body = { values: changes() };
    if (mode !== server.mode) body.mode = mode;
    if (pinChange()) {
      const fresh = $('pin-new').value;
      if (pinWanted && (!/^\d{4,8}$/.test(fresh) || fresh !== $('pin-again').value)) {
        say('save-state', 'Mã PIN gồm 4 đến 8 số, nhập hai lần giống nhau', true);
        $('pin-new').focus();
        return;
      }
      body.pin = pinWanted ? fresh : '';
    }
    $('save').disabled = true;
    say('save-state', 'Đang lưu…');
    const r = await api('POST', 'config', body);
    if (r.status === 403 && r.error === 'pin') return void showLock(r.state);
    if (r.status !== 200) {
      say('save-state', r.error === 'invalid' ? `Giá trị không hợp lệ: ${r.fields.join(', ')}` : 'Không lưu được', true);
      $('save').disabled = false;
      return;
    }
    if (body.pin !== undefined) pin = body.pin;
    server = null;
    await load();
    say('bt-msg', '');
    const warnings = [];
    if (r.warnings.includes('hdmi')) warnings.push('không đặt được công tắc HDMI');
    if (r.warnings.includes('voices')) warnings.push('không mở được lượt cài giọng đọc');
    if (warnings.length) say('save-state', `Đã lưu, nhưng ${warnings.join(', ')}`, true);
    else say('save-state', r.mode_switching ? 'Đã lưu, đang đổi chế độ…' : 'Đã lưu, áp dụng trong 1 phút');
  }

  const testValues = (keys) => Object.fromEntries(keys.map((k) => [k, draft[k]]));
  const SOUND = ['NOTIFY_AUDIO_DEVICE', 'NOTIFY_VOLUME', 'NOTIFY_HDMI_SOUND'];

  async function test(button, msg, path, body) {
    $(button).disabled = true;
    say(msg, 'Đang tạo tiếng…');
    const r = await api('POST', path, body);
    $(button).disabled = false;
    if (r.status === 403) return showLock(r.state);
    if (r.ok) {
      const by = r.engine === 'vieneu' ? 'bằng VieNeu' : r.engine === 'piper' ? 'bằng Piper' : 'tiếng bíp';
      return say(msg, r.muted ? `Đã phát ${by}, nhưng cổng HDMI đang tắt tiếng` : `Đã phát ${by}, bạn có nghe không?`, r.muted);
    }
    if (r.error === 'busy') return say(msg, 'Loa đang bận đọc thông báo, thử lại sau.', true);
    if (r.error === 'bt-offline') {
      return say(msg, 'Loa Bluetooth chưa kết nối được: bật loa, để gần máy rồi thử lại.', true);
    }
    const vieneuOnly = path === 'test-voice' && draft.NOTIFY_ENGINE === 'vieneu' && server.vieneu.state !== 'ready';
    return say(msg, vieneuOnly ? 'VieNeu chưa sẵn sàng.' : 'Không phát được: kiểm tra cổng phát tiếng và giọng đọc.', true);
  }

  async function machine(path, done) {
    const r = await api('POST', path, {});
    if (r.status === 403) return showLock(r.state);
    return say('machine-msg', r.ok ? done : 'Chưa thực hiện được (có thể đang chạy lệnh trước đó).', !r.ok);
  }

  // ---- Sự kiện ----
  const flip = (id, handler) => $(id).addEventListener('click', () => handler($(id).getAttribute('aria-checked') !== 'true'));
  flip('hdmi', (on) => set({ NOTIFY_HDMI_SOUND: on ? 'yes' : 'no' }));
  flip('notify', (on) => set({ NOTIFY_ENABLED: on ? 'yes' : 'no' }));
  flip('quiet', (on) => {
    const [from, to] = rangeOn(server.values.NOTIFY_QUIET_START, server.values.NOTIFY_QUIET_END)
      ? [server.values.NOTIFY_QUIET_START, server.values.NOTIFY_QUIET_END] : SAMPLE_DEFAULT.quiet;
    set({ NOTIFY_QUIET_START: on ? from : '', NOTIFY_QUIET_END: on ? to : '' });
  });
  flip('dim', (on) => {
    const [from, to] = rangeOn(server.values.DIM_START, server.values.DIM_END)
      ? [server.values.DIM_START, server.values.DIM_END] : SAMPLE_DEFAULT.dim;
    set({ DIM_START: on ? from : '', DIM_END: on ? to : '' });
  });
  flip('saver', (on) => {
    const keep = (key, fallback) => (isOn(server.values[key]) ? server.values[key] : fallback);
    if (on) set({ BURNIN_SAVER_EVERY_MIN: keep('BURNIN_SAVER_EVERY_MIN', '60'), BURNIN_SAVER_SEC: keep('BURNIN_SAVER_SEC', '60') });
    else set({ BURNIN_SAVER_EVERY_MIN: '0' });
  });
  flip('pin', (on) => { pinWanted = on; pinEditing = false; touched(); if (on && !server.pin_set) $('pin-new').focus(); });
  $('pin-change').addEventListener('click', () => { pinEditing = true; touched(); $('pin-new').focus(); });

  flip('bt', (on) => {
    const change = { NOTIFY_BLUETOOTH: on ? 'yes' : 'no' };
    if (!on && draft.NOTIFY_AUDIO_DEVICE.startsWith(BT_PREFIX)) {
      const hdmi = server.outputs.find((o) => o.hdmi && o.connected);
      change.NOTIFY_AUDIO_DEVICE = hdmi ? hdmi.id : '';
    }
    set(change);
  });
  $('bt-scan').addEventListener('click', btScan);
  $('bt-install').addEventListener('click', async () => {
    $('bt-install').hidden = true;
    await api('POST', 'voices', {});
    load(true);
  });

  $('unmute-now').addEventListener('click', async () => {
    // Lưu rỗng: dịch vụ đặt lại công tắc theo cấu hình đang có.
    const r = await api('POST', 'config', { values: {} });
    if (r.status === 403) return showLock(r.state);
    return load(true);
  });
  $('volume').addEventListener('input', () => set({ NOTIFY_VOLUME: $('volume').value }));
  for (const [id, key] of [['quiet-from', 'NOTIFY_QUIET_START'], ['quiet-to', 'NOTIFY_QUIET_END']]) {
    // Đang gõ dở giờ thì ô trả chuỗi trống: không lấy, kẻo công tắc tự tắt.
    $(id).addEventListener('change', () => { if ($(id).value) set({ [key]: $(id).value }); });
  }
  for (const [id, key] of [['poll', 'NOTIFY_POLL_SEC'], ['show', 'NOTIFY_SHOW_SEC'], ['rotate', 'KHO_ROTATE_SEC'], ['voice', 'NOTIFY_VIENEU_VOICE']]) {
    $(id).addEventListener('change', () => set({ [key]: $(id).value }));
  }

  $('save').addEventListener('click', save);
  $('discard').addEventListener('click', () => { adopt(server); say('save-state', 'Chưa thay đổi'); touched(); });
  $('close').addEventListener('click', () => {
    if (dirty() && !closeAsked) {
      closeAsked = true;
      $('close').textContent = 'Đóng, bỏ thay đổi';
      return;
    }
    closePage();
  });

  $('test-sound').addEventListener('click', () => {
    const output = server.outputs.find((o) => o.id === draft.NOTIFY_AUDIO_DEVICE);
    if (output && output.hdmi && output.sound_on !== null && draft.NOTIFY_HDMI_SOUND === 'no') {
      say('sound-msg', 'HDMI đang tắt tiếng, bật lên rồi thử lại.', true);
      return;
    }
    test('test-sound', 'sound-msg', 'test-sound', { values: testValues(SOUND) });
  });
  $('test-voice').addEventListener('click', () => test('test-voice', 'voice-msg', 'test-voice', {
    values: testValues([...SOUND, 'NOTIFY_ENGINE', 'NOTIFY_VIENEU_VOICE']), text: $('sample').value,
  }));
  $('install-voices').addEventListener('click', async () => {
    $('install-voices').hidden = true;
    await api('POST', 'voices', {});
    load(true);
  });

  $('restart-browser').addEventListener('click', () => machine('restart', 'Đang mở lại trình duyệt…'));
  $('update').addEventListener('click', () => machine('update', 'Đang cập nhật. Nếu có bản mới, màn hình sẽ mở lại sau vài phút.'));
  $('reboot').addEventListener('click', () => { $('reboot-confirm').hidden = false; });
  $('reboot-no').addEventListener('click', () => { $('reboot-confirm').hidden = true; });
  $('reboot-yes').addEventListener('click', () => { $('reboot-confirm').hidden = true; machine('reboot', 'Đang khởi động lại máy…'); });

  // ---- Khoá PIN ----
  for (const key of ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'Xoá', '0']) {
    const b = el('button', key);
    b.type = 'button';
    b.addEventListener('click', () => {
      const input = $('lock-pin');
      input.value = key === 'Xoá' ? input.value.slice(0, -1) : (input.value + key).slice(0, 8);
    });
    $('keypad').appendChild(b);
  }
  $('lock-form').addEventListener('submit', (e) => {
    e.preventDefault();
    pin = $('lock-pin').value.replace(/\D/g, '');
    say('lock-msg', '');
    if (pin) load();
  });
  $('lock-close').addEventListener('click', closePage);

  for (const type of ['keydown', 'pointerdown', 'pointermove', 'wheel']) {
    addEventListener(type, () => { lastInput = Date.now(); }, { capture: true, passive: true });
  }
  setInterval(() => {
    if (Date.now() - lastInput >= IDLE_CLOSE_MS) closePage();
  }, 5000);
  // Trạng thái máy (VieNeu đang cài, đang nạp; cổng cắm thêm) làm mới mỗi 5 giây.
  setInterval(() => { if ($('lock').hidden) load(true); }, 5000);

  load();
})();
