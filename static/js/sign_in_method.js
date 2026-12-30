// The form of a sign-in method: its Test button, the table of what the groups there give, and the list of the directory's groups to choose from.
(() => {
    const form = document.getElementById('sign-in-method'), button = document.getElementById('try'), at = id => document.getElementById(id);
    const LOOKS = new Map([[true, ['check-circle', 'success']], [null, ['info-circle', 'secondary']], [false, ['x-circle', 'danger']]]);
    // asks the server with what the form says, before it is saved
    async function ask(by, extra) {
        const body = new FormData(form);
        for (const [name, value] of Object.entries(extra)) body.append(name, value);
        by.disabled = true;
        try {
            const response = await fetch(button.dataset.url, {method: 'POST', body});
            if (response.ok) return await response.json();
        } catch { /* told as not answering */ } finally {
            by.disabled = false;
        }
        return {rows: [[false, button.dataset.lost]], groups: []};
    }
    function tell(list, rows) {
        list.replaceChildren(...rows.map(([good, text]) => {
            const row = document.createElement('li'), icon = document.createElement('i'), [name, color] = LOOKS.get(good);
            icon.className = `bi bi-${name} text-${color} me-2`;
            icon.setAttribute('aria-hidden', 'true');
            row.append(icon, text);
            return row;
        }));
    }
    const suggest = groups => at('there')?.replaceChildren(...groups.slice(0, 1000).map(([name]) => new Option('', name)));
    button.addEventListener('click', async () => {
        at('tried').textContent = '…';
        const told = await ask(button, {who: at('who')?.value || ''});
        tell(at('tried'), told.rows);
        suggest(told.groups || []);
    });

    const table = at('mapping');
    if (!table) return;
    const touched = () => form.dispatchEvent(new Event('input', {bubbles: true}));  // the warning about what is not saved listens for it
    const written = row => row.querySelector('input').value.trim() || row.querySelector('select').value;
    function line(there, to) {
        const last = table.lastElementChild, row = last && !written(last) ? last : last.cloneNode(true);
        row.querySelector('input').value = there;
        row.querySelector('select').value = to;
        table.append(row);
        return row;
    }
    at('mapping-more').addEventListener('click', () => {
        const row = table.lastElementChild.cloneNode(true);
        row.querySelector('input').value = row.querySelector('select').value = '';
        table.append(row);
        row.querySelector('input').focus();
    });
    table.addEventListener('click', event => {
        const row = event.target.closest('[data-drop]')?.closest('.mapping-row');
        if (!row) return;
        if (table.children.length > 1) row.remove();
        else row.querySelector('input').value = row.querySelector('select').value = '';
        touched();
    });

    const load = at('groups-load');
    if (!load) return;
    const pick = at('groups-pick'), list = at('groups-list'), find = at('groups-find'), add = at('groups-add');
    const boxes = () => [...list.querySelectorAll('input')];
    function count() {
        const chosen = boxes().filter(box => box.checked).length;
        at('groups-count').textContent = pick.dataset.count.replace('%(chosen)s', chosen).replace('%(all)s', boxes().length);
        add.disabled = !chosen;
    }
    function draw(groups) {
        const had = new Set([...table.querySelectorAll('input')].map(input => input.value.trim().toLowerCase()));
        list.replaceChildren(...groups.map(([name, about]) => {
            const label = document.createElement('label'), box = document.createElement('input'), text = document.createElement('span'), whole = document.createElement('small');
            Object.assign(box, {type: 'checkbox', className: 'form-check-input flex-shrink-0', value: name});
            box.dataset.forget = '';
            text.append(/^\s*\w+=((?:\\.|[^,\\])+)/.exec(name)?.[1].replace(/\\(.)/g, '$1') ?? name);
            whole.textContent = [name, about, had.has(name.toLowerCase()) && pick.dataset.there].filter(Boolean).join(' · ');
            text.append(whole);
            label.append(box, text);
            return label;
        }));
        find.value = '';
        count();
    }
    load.addEventListener('click', async () => {
        at('groups-told').textContent = '…';
        const {rows, groups, note} = await ask(load, {groups: '1'});
        const some = Boolean(groups?.length);
        tell(at('groups-told'), some ? note ? [[null, note]] : [] : rows.filter(row => row[0] === false));
        pick.hidden = !some;
        if (!some) return;
        suggest(groups);
        draw(groups);
        find.focus();
    });
    list.addEventListener('change', count);
    for (const type of ['input', 'change']) pick.addEventListener(type, event => event.stopPropagation());  // choosing saves nothing
    find.addEventListener('input', () => {
        const words = find.value.trim().toLowerCase();
        for (const label of list.children) label.hidden = !label.textContent.toLowerCase().includes(words);
    });
    find.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
    add.addEventListener('click', () => {
        for (const box of boxes().filter(box => box.checked)) line(box.value, at('groups-to').value);
        pick.hidden = true;
        touched();
        table.lastElementChild.querySelector('select').focus();
    });
})();
