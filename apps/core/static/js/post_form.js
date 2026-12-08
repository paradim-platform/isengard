// The page's single POST form (#post-form, base.html). A row button submits it to its own formaction (delete an album or a
// project, revoke a token), so that the rows hold neither a form nor a CSRF token. A button with data-confirm asks first.
// A static file rather than an inline script: it is the way to a Content-Security-Policy without 'unsafe-inline'.
//
// The question goes to the page's confirmation dialog (partials/confirm_dialog.html), in the Isengard theme, rather than
// to window.confirm: its title is the button's data-confirm-title, its red button reads data-confirm-label. The same
// dialog answers the hx-confirm of HTMX (remove series). Without the dialog, window.confirm still asks.
// Both may sit on an ancestor instead (the table of a list), set once rather than on each of its rows' buttons.
(() => {
    const dialog = document.getElementById('confirm-dialog');
    const inherited = (element, name) => element.closest(`[data-confirm-${name}]`)?.getAttribute(`data-confirm-${name}`);

    // Resolves to true when the user confirms; Cancel, Escape and a click beside the panel resolve to false.
    function askConfirmation(message, title, label) {
        if (!dialog) return Promise.resolve(window.confirm(message));
        dialog.querySelector('#confirm-dialog-title').textContent = title || dialog.dataset.defaultTitle;
        dialog.querySelector('#confirm-dialog-message').textContent = message;
        dialog.querySelector('#confirm-dialog-confirm').textContent = label || dialog.dataset.defaultLabel;
        dialog.returnValue = '';
        dialog.showModal();
        return new Promise((resolve) => {
            dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), {once: true});
        });
    }

    if (dialog) {
        // A click on the backdrop lands on the dialog itself, outside its panel: it cancels. Only when it also started
        // there: a press in the panel (selecting the message) released over the backdrop is no click beside it.
        let pressedOnBackdrop = false;
        dialog.addEventListener('mousedown', (event) => { pressedOnBackdrop = event.target === dialog; });
        dialog.addEventListener('click', (event) => {
            if (event.target === dialog && pressedOnBackdrop) dialog.close('cancel');
        });
    }

    document.addEventListener('submit', (event) => {
        const submitter = event.submitter;
        const message = submitter?.dataset.confirm;
        if (!message) return;
        // The second submit, once confirmed, goes through.
        if (submitter.dataset.confirmed) {
            delete submitter.dataset.confirmed;
            return;
        }
        event.preventDefault();
        const form = event.target;
        askConfirmation(message, inherited(submitter, 'title'), inherited(submitter, 'label')).then((confirmed) => {
            // A button gone from the page while the dialog was open (its row swapped) can no longer submit.
            if (!confirmed || !submitter.isConnected) return;
            submitter.dataset.confirmed = 'true';
            // With the submitter, so that its formaction, name and value are sent as on a direct click.
            form.requestSubmit(submitter);
        });
    });

    // hx-confirm: HTMX hands over the question and the request to send, skipping its own window.confirm.
    document.addEventListener('htmx:confirm', (event) => {
        const question = event.detail.question;
        if (!question) return;
        event.preventDefault();
        const element = event.detail.elt;
        askConfirmation(question, inherited(element, 'title'), inherited(element, 'label')).then((confirmed) => {
            if (confirmed) event.detail.issueRequest(true);
        });
    });
})();
