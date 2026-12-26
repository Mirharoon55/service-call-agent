// The chat button for any website:  <script src="https://your-server/chat.js" defer></script>
// The chat itself runs in a frame, so the website's styles and scripts can't touch it, and it can't touch them.
(() => {
  if (window.serviceChat) return;
  window.serviceChat = true;
  const page = new URL('/chat', document.currentScript.src).href;
  const color = document.currentScript.dataset.color || '#a8480f';
  const small = matchMedia('(max-width: 520px)');
  const store = {
    get() { try { return sessionStorage.getItem('service-chat') === 'open'; } catch { return false; } },
    set(open) { try { sessionStorage.setItem('service-chat', open ? 'open' : ''); } catch {} },
  };
  let frame = null;

  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = document.currentScript.dataset.label || 'Chat with us';
  button.setAttribute('aria-expanded', 'false');
  Object.assign(button.style, {
    position: 'fixed', right: '20px', bottom: '20px', zIndex: 2147483000, padding: '14px 22px', border: '0',
    borderRadius: '28px', background: color, color: '#fff', font: '600 16px/1.2 "Segoe UI",system-ui,sans-serif',
    boxShadow: '0 4px 16px rgba(0,0,0,.25)', cursor: 'pointer',
  });

  function place() {
    if (!frame) return;
    Object.assign(frame.style, small.matches
      ? {inset: '0', width: '100%', height: '100%', borderRadius: '0'}
      : {inset: 'auto 20px 20px auto', width: '380px', height: 'min(620px, calc(100vh - 40px))', borderRadius: '14px'});
  }
  function show(open, focus) {
    if (open && !frame) {  // the page loads nothing until someone wants to chat
      frame = document.createElement('iframe');
      frame.src = page;
      frame.title = 'Chat';
      Object.assign(frame.style, {position: 'fixed', zIndex: 2147483001, border: '0', background: '#fff',
        colorScheme: 'light', boxShadow: '0 8px 40px rgba(0,0,0,.3)'});
      frame.onload = () => { if (focus) tell(); };
      document.body.append(frame);
      place();
    }
    if (frame) frame.style.display = open ? 'block' : 'none';
    button.style.display = open ? 'none' : 'block';
    button.setAttribute('aria-expanded', String(open));
    store.set(open);
    if (focus) open ? tell() : button.focus();
  }
  function tell() {
    frame.focus();
    frame.contentWindow.postMessage('service-chat-open', new URL(page).origin);
  }

  button.onclick = () => show(true, true);
  small.addEventListener('change', place);
  addEventListener('message', e => {
    if (frame && e.source === frame.contentWindow && e.data === 'service-chat-close') show(false, true);
  });
  document.body.append(button);
  if (store.get()) show(true, false);
})();
