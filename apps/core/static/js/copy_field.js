// The Copy button of a field (partials/token_copy_field.html: a token, the URL of an API, a code example): copies the text of
// the element its data-copy names. Delegated to the document, so that it also serves the token dialogs HTMX swaps in. The
// button carries its translated labels (data-copied-label, data-manual-label). A static file, like post_form.js: cached once
// rather than repeated in every page (test_budgets), and the way to a Content-Security-Policy without 'unsafe-inline'.
document.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-copy]');
    if (!button) return;
    const source = document.getElementById(button.dataset.copy);
    const label = button.querySelector('[data-copy-label]');
    // Kept from the first click: a second one within 2 s would otherwise keep "Copied!" for good.
    button.dataset.idleLabel ??= label.textContent;
    try {
        await navigator.clipboard.writeText(source.textContent.trim());
        label.textContent = button.dataset.copiedLabel;
    } catch {
        // The Clipboard API needs a secure context (HTTPS or localhost): select the text for a manual copy instead.
        window.getSelection().selectAllChildren(source);
        label.textContent = button.dataset.manualLabel;
    }
    clearTimeout(button.copyReset);
    button.copyReset = setTimeout(() => { label.textContent = button.dataset.idleLabel; }, 2000);
});
