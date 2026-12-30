// The hosts that a long inventory leaves out of a list (instances/other_hosts.html): what is typed is looked for in the panel, and the one
// chosen comes into the list above, chosen. Its dialog may be read later, so the document listens.
(() => {
    let timer, asked = 0;
    document.addEventListener('input', event => {
        const box = event.target.closest('[data-other-hosts]');
        if (!box) return;
        const list = box.querySelector('.list-group'), text = event.target.value.trim(), mine = ++asked;
        clearTimeout(timer);
        if (text.length < 2) return list.replaceChildren();
        timer = setTimeout(async () => {
            let found;
            try { ({found} = await (await panelFetch(box.dataset.otherHosts + '?q=' + encodeURIComponent(text))).json()); } catch { return; }
            if (mine !== asked) return;
            list.replaceChildren(...found.map(({value, text}) => Object.assign(document.createElement('button'), {type: 'button', className: 'list-group-item list-group-item-action py-1', value, textContent: text})));
            if (!found.length) list.textContent = list.dataset.none;
        }, 250);
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Enter' && event.target.matches('[data-other-hosts] input')) event.preventDefault();  // it is in a form
    });
    document.addEventListener('click', event => {
        const button = event.target.closest('[data-other-hosts] button');
        if (!button) return;
        const box = button.closest('[data-other-hosts]'), select = document.getElementById(box.dataset.select);
        if (![...select.options].some(option => option.value === button.value)) select.add(new Option(button.textContent, button.value));
        select.value = button.value;
        select.disabled = false;
        select.dispatchEvent(new Event('change', {bubbles: true}));
        box.querySelector('input').value = '';
        box.querySelector('.list-group').replaceChildren();
        select.focus();
    });
})();
