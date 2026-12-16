const out = document.getElementById('out');
const form = document.getElementById('form');
const cmd = document.getElementById('cmd');
const history = [];
let pos = -1;

function calc(expr) {
  if (!/^[0-9+\-*/(). %]+$/.test(expr)) throw new Error('bad');
  return Function('"use strict"; return (' + expr + ')')();
}

function run(raw) {
  const [name, ...rest] = raw.trim().split(/\s+/);
  const arg = rest.join(' ');
  switch ((name || '').toLowerCase()) {
    case '': return '';
    case 'help': return 'الأوامر:\nhelp - المساعدة\nabout - عن التطبيق\necho كلام - طباعة\ncalc 2+3 - حاسبة\ntime - الوقت\nclear - مسح';
    case 'about': return 'NOVA EXECUTOR: منفذ أوامر عربي آمن للتدريب.';
    case 'echo': return arg;
    case 'calc': try { return String(calc(arg)); } catch { return 'خطأ: اكتب عملية صحيحة، مثال calc 2+3'; }
    case 'time': return new Date().toLocaleString('ar-EG');
    case 'clear': out.textContent = ''; return '';
    default: return 'أمر غير معروف: ' + name + ' — اكتب help';
  }
}

form.addEventListener('submit', (e) => {
  e.preventDefault();
  const value = cmd.value;
  if (value.trim()) { history.unshift(value); pos = -1; }
  const result = run(value);
  out.textContent += '\nnova> ' + value + (result ? '\n' + result : '');
  out.scrollTop = out.scrollHeight;
  cmd.value = '';
  cmd.focus();
});

cmd.addEventListener('keydown', (e) => {
  if (e.key === 'ArrowUp' && pos < history.length - 1) { pos++; cmd.value = history[pos]; e.preventDefault(); }
  if (e.key === 'ArrowDown' && pos > 0) { pos--; cmd.value = history[pos]; e.preventDefault(); }
});
