// The pie charts of a page (instances/pies.html): asked for once the page is shown, and again every five minutes. The part that the
// pointer is on, in the pie or in its list, stands out, and the middle tells its share.
for (const box of document.querySelectorAll('[data-pies]')) {
    let shown = null;
    const load = async () => {
        try {
            const html = await (await panelFetch(box.dataset.pies, AbortSignal.timeout(30000))).text();
            if (html === shown) return;
            const first = shown === null;
            shown = html;
            box.innerHTML = html;
            if (first && window.whenSeen) for (const card of box.querySelectorAll('.pie-card, .busiest')) {  // drawn round the first time only, as each comes into view
                card.classList.add('pies-wait');
                whenSeen(card, () => card.classList.replace('pies-wait', 'pies-new'));
            }
        } catch {
            if (shown === null) panelFeedback.failed(box, load);
        }
    };
    if (box.dataset.pies) load();  // a page that has them already gives no address
    if (box.dataset.pies) setInterval(() => { if (!document.hidden && !window.sessionEnded && !box.matches(':hover, :focus-within')) load(); }, 300000);

    const light = part => {
        for (const card of box.querySelectorAll('[data-pie]')) {
            const own = part?.closest('[data-pie]') === card, middle = card.querySelector('[data-middle]'), under = card.querySelector('[data-under]');
            middle.dataset.says ??= middle.textContent;
            under.dataset.says ??= under.textContent;
            card.classList.toggle('pie-lit', own);
            for (const one of card.querySelectorAll('[data-part]')) one.classList.toggle('lit', own && one.dataset.part === part.dataset.part);
            const row = own && card.querySelector('li[data-part="' + part.dataset.part + '"]');
            middle.textContent = row ? row.dataset.percent : middle.dataset.says;
            under.textContent = row ? row.children[1].textContent : under.dataset.says;
        }
    };
    box.addEventListener('pointerover', event => light(event.target.closest('[data-part]')));
    box.addEventListener('pointerleave', () => light(null));
    box.addEventListener('focusin', event => light(event.target.closest('[data-part]')));
    box.addEventListener('focusout', () => light(null));
}
