const root = document.getElementById('root');
const title = el('strong', 'grow');
const count = el('span', 'num');
const header = el('header');
header.append(title, count);
const editor = el('textarea');
editor.placeholder = '记下一点想法…';
editor.setAttribute('aria-label', '便签内容');
editor.disabled = true;
const clear = kit.button('清空', {onClick: () => {
    editor.value = '';
    change();
    editor.focus();
}});
root.append(header, editor, clear);

function update() {
    count.textContent = Array.from(editor.value).length + ' 字';
    clear.disabled = !editor.value;
}
function change() {
    update();
    drifox.rpc('change', {text: editor.value});
}
editor.addEventListener('input', change);
drifox.on('state', state => {
    title.textContent = state.title;
    editor.value = state.draft;
    editor.disabled = false;
    update();
});
update();
