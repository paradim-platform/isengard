// The keywords field of the album forms (FEAT-06): <input data-keyword-picker data-suggestions="[...]"> holds the keywords
// separated by commas, which Tom Select shows as chips, suggesting the keywords of the project and accepting new ones.
// Without JavaScript the field stays a text input: the server splits it on the commas. Tom Select is loaded by the page
// (partials/tomselect_users.html), before this file.
document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('input[data-keyword-picker]').forEach((input) => {
        const suggestions = JSON.parse(input.dataset.suggestions || '[]');
        new TomSelect(input, {
            plugins: ['remove_button'],
            delimiter: ',',
            persist: false,
            create: (name) => ({value: name.trim(), text: name.trim()}),
            createFilter: (name) => name.trim().length > 0 && name.trim().length <= 64,
            options: suggestions.map((name) => ({value: name, text: name})),
            maxItems: 20,
            hideSelected: true,
        });
    });
});
