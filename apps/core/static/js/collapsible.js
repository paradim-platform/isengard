// A text folded to a few lines (data-collapsible, with Tailwind's line-clamp-*): its toggle (data-collapsible-toggle="<id>")
// shows only when the text is cut, and unfolds or folds it. Without JavaScript the text stays folded; its copy button copies it whole.
document.querySelectorAll('[data-collapsible-toggle]').forEach((toggle) => {
    const text = document.getElementById(toggle.dataset.collapsibleToggle);
    if (!text || text.scrollHeight <= text.clientHeight + 1) {
        return;
    }
    const clamp = [...text.classList].find((name) => name.startsWith('line-clamp-'));
    toggle.hidden = false;
    toggle.addEventListener('click', () => {
        const expanded = toggle.getAttribute('aria-expanded') === 'true';
        text.classList.toggle(clamp, expanded);
        toggle.setAttribute('aria-expanded', String(!expanded));
        toggle.textContent = expanded ? toggle.dataset.more : toggle.dataset.less;
    });
});
