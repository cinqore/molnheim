// The Test button of a sign-in method: asks its server with what the form says, before it is saved.
(() => {
    const form = document.getElementById('sign-in-method'), button = document.getElementById('try'), list = document.getElementById('tried');
    const LOOKS = new Map([[true, ['check-circle', 'success']], [null, ['info-circle', 'secondary']], [false, ['x-circle', 'danger']]]);
    button.addEventListener('click', async () => {
        const body = new FormData(form);
        body.append('who', document.getElementById('who')?.value || '');
        button.disabled = true;
        list.textContent = '…';
        let rows = [[false, button.dataset.lost]];
        try {
            const response = await fetch(button.dataset.url, {method: 'POST', body});
            if (response.ok) {
                const told = await response.json();
                rows = told.rows;
                document.getElementById('there')?.replaceChildren(...(told.groups || []).map(name => new Option('', name)));
            }
        } catch { /* told as not answering */ }
        list.replaceChildren(...rows.map(([good, text]) => {
            const row = document.createElement('li'), icon = document.createElement('i'), [name, color] = LOOKS.get(good);
            icon.className = `bi bi-${name} text-${color} me-2`;
            icon.setAttribute('aria-hidden', 'true');
            row.append(icon, text);
            return row;
        }));
        button.disabled = false;
    });
    const table = document.getElementById('mapping');
    document.getElementById('mapping-more')?.addEventListener('click', () => {
        const row = table.lastElementChild.cloneNode(true);
        row.querySelector('input').value = row.querySelector('select').value = '';
        table.append(row);
        row.querySelector('input').focus();
    });
    table?.addEventListener('click', event => {
        const row = event.target.closest('[data-drop]')?.closest('.mapping-row');
        if (!row) return;
        if (table.children.length > 1) row.remove();
        else row.querySelector('input').value = row.querySelector('select').value = '';
        form.dispatchEvent(new Event('input', {bubbles: true}));  // the warning about what is not saved listens for it
    });
})();
