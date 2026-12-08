// Tags explorer of a study (templates/series_tags.html), after https://github.com/paradim-platform/dicom-tags-explorer.
//
// The page lists the series of the study; the instances of a series come from the `series_tag_instances` view when the
// series is first shown, and the header of each instance from the `instance_tags` view. It is shown as a tree (sections > elements > items >
// elements...) flattened into rows, of which only those in view are rendered: fully expanded headers of tens of thousands
// of elements stay fast. The expanded sequences and the selected tag are keyed by their path of tags, so that they carry
// over from one instance to the next, and from one series to the next: comparing a tag across a series is a matter of
// Alt+↓, across the series of the study of Alt+Shift+↓.
//
// DICOM values are data from the files: they only ever become text nodes, never HTML.
(() => {
    'use strict';

    const config = JSON.parse(document.getElementById('tags-explorer-config').textContent);

    const ROW_HEIGHT = 26;
    const OVERSCAN = 10;
    const INDENT = 18;
    // Headers with more nodes than this start with collapsed sequences.
    const AUTO_EXPAND_LIMIT = 2000;
    // Headers kept in memory; older ones are fetched again when revisited.
    const MAX_CACHED = 50;

    const VR_NAMES = {
        AE: 'Application Entity', AS: 'Age String', AT: 'Attribute Tag', CS: 'Code String', DA: 'Date', DS: 'Decimal String',
        DT: 'Date Time', FD: 'Floating Point Double', FL: 'Floating Point Single', IS: 'Integer String', LO: 'Long String',
        LT: 'Long Text', OB: 'Other Byte', OD: 'Other Double', OF: 'Other Float', OL: 'Other Long', OV: 'Other 64-bit Very Long',
        OW: 'Other Word', PN: 'Person Name', SH: 'Short String', SL: 'Signed Long', SQ: 'Sequence of Items', SS: 'Signed Short',
        ST: 'Short Text', SV: 'Signed 64-bit Very Long', TM: 'Time', UC: 'Unlimited Characters', UI: 'Unique Identifier (UID)',
        UL: 'Unsigned Long', UN: 'Unknown', UR: 'URI/URL', US: 'Unsigned Short', UT: 'Unlimited Text', UV: 'Unsigned 64-bit Very Long',
    };

    const STRINGS = config.strings;
    const pluralRules = new Intl.PluralRules(document.documentElement.lang || 'en');

    /** The translated text ``key`` (from the view), its ``%(name)s`` placeholders filled from ``params``. */
    function t(key, params = {}) {
        return STRINGS[key].replace(/%\((\w+)\)s/g, (_, name) => params[name]);
    }

    /** The counted text ``key``, in the plural form of ``count``. */
    function tn(key, count) {
        const forms = STRINGS[key];
        return (pluralRules.select(count) === 'one' ? forms.one : forms.other).replace('%(count)s', count.toLocaleString());
    }

    const $ = (id) => document.getElementById(id);
    const ui = {
        filter: $('tags-filter'),
        count: $('tags-filter-count'),
        expandAll: $('tags-expand-all'),
        collapseAll: $('tags-collapse-all'),
        showKeyword: $('tags-show-keyword'),
        showName: $('tags-show-name'),
        nameHeader: $('tags-name-header'),
        prev: $('tags-prev'),
        next: $('tags-next'),
        position: $('tags-instance-position'),
        seriesNav: $('tags-series-nav'),
        seriesPrev: $('tags-series-prev'),
        seriesNext: $('tags-series-next'),
        seriesPosition: $('tags-series-position'),
        seriesTitle: $('tags-series-title'),
        instances: $('tags-instances'),
        summary: $('tags-summary'),
        grid: $('tags-grid'),
        viewport: $('tags-viewport'),
        spacer: $('tags-spacer'),
        message: $('tags-message'),
        details: $('tags-details'),
    };

    const initial = initialPosition();
    const state = {
        seriesIndex: initial.seriesIndex,
        index: 0,
        // The instance of the URL, selected once the instances of its series are listed.
        pendingInstance: initial.instanceId,
        listings: new Map(), // series ID -> {status: 'loading' | 'ok' | 'failed', instances, message}
        results: new Map(), // instance ID -> {status: 'loading' | 'ok' | 'failed', header, tree, message}
        query: '',
        terms: [],
        filter: undefined,
        showNames: false,
        selectedKey: undefined,
        expandMode: 'auto', // 'auto' | 'all' | 'none'
        overrides: new Map(), // node key -> expanded
        rows: [],
    };

    // ---------------------------------------------------------------------
    // DOM helpers
    // ---------------------------------------------------------------------

    /** h('div', {class: '…', onclick: fn}, child, …): children that are not nodes become text nodes. */
    function h(tag, attrs, ...children) {
        const node = document.createElement(tag);
        for (const [name, value] of Object.entries(attrs || {})) {
            if (value === undefined || value === null || value === false) continue;
            if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
            else node.setAttribute(name, value === true ? '' : value);
        }
        return fill(node, ...children);
    }

    /** Replace the children of ``node``: arrays are flattened, and missing ones (`cond && child`) left out. */
    function fill(node, ...children) {
        const kept = children.flat(Infinity).filter((child) => child !== undefined && child !== null && child !== false);
        node.replaceChildren(...kept.map((child) => (child instanceof Node ? child : String(child))));
        return node;
    }

    /** ``text`` with the filter terms highlighted. */
    function highlight(text) {
        if (!state.terms.length || !text) return text;
        const lower = text.toLowerCase();
        const ranges = [];
        for (const term of state.terms) {
            for (let at = lower.indexOf(term); at >= 0; at = lower.indexOf(term, at + term.length)) ranges.push([at, at + term.length]);
        }
        if (!ranges.length) return text;
        ranges.sort((a, b) => a[0] - b[0]);
        const parts = [];
        let position = 0;
        for (const [start, end] of ranges) {
            if (end <= position) continue;
            const from = Math.max(start, position);
            if (from > position) parts.push(text.slice(position, from));
            parts.push(h('mark', {class: 'rounded-sm bg-amber-400/30 text-amber-100'}, text.slice(from, end)));
            position = end;
        }
        parts.push(text.slice(position));
        return parts;
    }

    async function copyText(text) {
        try {
            await navigator.clipboard.writeText(text);
            return true;
        } catch {
            const area = h('textarea', {class: 'fixed -left-[9999px]'});
            area.value = text;
            document.body.append(area);
            area.select();
            const copied = document.execCommand('copy');
            area.remove();
            return copied;
        }
    }

    function copyButton(text, label = t('copy')) {
        const button = h('button', {
            type: 'button',
            title: t('copyTitle'),
            class: 'rounded border border-white/15 px-1.5 py-0.5 text-[11px] text-slate-300 transition hover:bg-white/10',
            onclick: async () => {
                if (!(await copyText(text))) return;
                button.textContent = t('copied');
                setTimeout(() => (button.textContent = label), 1200);
            },
        }, label);
        return button;
    }

    // ---------------------------------------------------------------------
    // Formatting
    // ---------------------------------------------------------------------

    function formatBytes(size) {
        if (size === null || size === undefined) return '';
        if (size < 1024) return `${size} B`;
        const units = ['KB', 'MB', 'GB', 'TB'];
        let value = size / 1024;
        let unit = 0;
        while (value >= 1024 && unit < units.length - 1) {
            value /= 1024;
            unit++;
        }
        return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
    }

    const hexBytes = (hex, maxBytes = Infinity) => (hex.match(/../g) || []).slice(0, maxBytes).join(' ');

    /** One-line summary of a value, as shown in the table. */
    function formatValue(el, maxLength = 512) {
        let text;
        switch (el.kind) {
            case 'empty':
                return '';
            case 'sequence':
                return tn('items', el.valueCount);
            case 'pixel-data':
                return t('pixelDataSummary', {size: el.undefinedLength ? t('encapsulated') : formatBytes(el.length)});
            case 'bytes':
                if (el.values.length) {
                    text = el.values.join('\\');
                } else {
                    text = hexBytes(el.hex || '', 48);
                    if (el.length > 48) text += ` … (${formatBytes(el.length)})`;
                }
                break;
            default:
                text = el.values.join('\\');
                if (el.valueCount > el.values.length) text += ` ${t('moreValues', {count: el.valueCount.toLocaleString()})}`;
        }
        text = text.replace(/[\r\n\t]+/g, ' ');
        return text.length > maxLength ? `${text.slice(0, maxLength)}…` : text;
    }

    function vrTitle(el) {
        const params = {vr: el.vr, name: VR_NAMES[el.vr] || t('unknown'), encoded: el.encodedVr};
        if (el.encodedVr) return t('vrEncoded', params);
        return el.vrSource === 'implicit' ? t('vrImplicit', params) : `${el.vr} (${params.name})`;
    }

    function vrDescription(el) {
        const params = {vr: el.vr, name: VR_NAMES[el.vr] || t('unknown'), encoded: el.encodedVr};
        if (el.encodedVr) return t('vrEncodedDetails', params);
        return t(el.vrSource === 'explicit' ? 'vrExplicitDetails' : 'vrImplicitDetails', params);
    }

    const formatOffset = (offset) => (offset === null || offset === undefined ? '—' : `${offset} (0x${offset.toString(16).toUpperCase()})`);
    const formatLength = (length, undefinedLength) => (undefinedLength ? t('undefinedLength') : length === null || length === undefined ? '—' : tn('bytes', length));

    // ---------------------------------------------------------------------
    // Tree
    // ---------------------------------------------------------------------

    function buildTree(header) {
        const elements = [];
        const byKey = new Map();
        let nodeCount = 0;

        const elementNodes = (list, parent) =>
            list.map((el) => {
                const key = `${parent.key}/${el.tag}`;
                const value = formatValue(el);
                const node = {kind: 'element', key, parent, el, value, children: undefined};
                node.searchText = [el.tag, el.tag.slice(1, 10), el.tag.replace(/[(),]/g, ''), el.keyword, el.name, value, el.annotation || '']
                    .join('\n')
                    .toLowerCase();
                nodeCount++;
                elements.push(node);
                if (el.items) {
                    node.children = el.items.map((item, index) => {
                        const itemNode = {kind: 'item', key: `${key}[${index}]`, parent: node, item, index, children: []};
                        nodeCount++;
                        itemNode.children = elementNodes(item.elements, itemNode);
                        return itemNode;
                    });
                }
                return node;
            });

        const sections = [];
        if (header.meta.length) {
            const meta = {kind: 'section', key: 'meta', title: 'File Meta Information', children: []};
            meta.children = elementNodes(header.meta, meta);
            sections.push(meta);
        }
        const dataset = {kind: 'section', key: 'dataset', title: 'Data Set', children: []};
        dataset.children = elementNodes(header.dataset, dataset);
        sections.push(dataset);

        const index = (node) => {
            if (!byKey.has(node.key)) byKey.set(node.key, node);
            (node.children || []).forEach(index);
        };
        sections.forEach(index);
        return {sections, elements, byKey, nodeCount};
    }

    /** The elements matching every term (tag, keyword, name or value), and their ancestors, shown expanded for context. */
    function filterTree(tree, terms) {
        if (!terms.length) return undefined;
        const matches = new Set();
        const ancestors = new Set();
        for (const node of tree.elements) {
            if (!terms.every((term) => node.searchText.includes(term))) continue;
            matches.add(node);
            for (let parent = node.parent; parent && !ancestors.has(parent); parent = parent.parent) ancestors.add(parent);
        }
        return {matches, ancestors};
    }

    function isExpanded(tree, node) {
        const override = state.overrides.get(node.key);
        if (override !== undefined) return override;
        if (node.kind !== 'element') return true; // sections and items are open by default
        if (state.expandMode === 'auto') return tree.nodeCount <= AUTO_EXPAND_LIMIT;
        return state.expandMode === 'all';
    }

    function visibleRows(tree, filter) {
        const rows = [];
        const walk = (nodes, depth, insideMatch) => {
            for (const node of nodes) {
                const match = filter ? filter.matches.has(node) : false;
                const forced = !insideMatch && filter ? filter.ancestors.has(node) : false;
                if (filter && !insideMatch && !match && !forced) continue;
                const children = node.children || [];
                const expandable = children.length > 0;
                const expanded = expandable && (forced || isExpanded(tree, node));
                rows.push({node, depth, expandable, expanded, match});
                // Section children are not indented.
                if (expanded) walk(children, node.kind === 'section' ? depth : depth + 1, insideMatch || match);
            }
        };
        walk(tree.sections, 0, false);
        return rows;
    }

    /** Path of an element, e.g. "ReferencedSeriesSequence[0].SeriesInstanceUID" and "(0008,1115)[0].(0020,000E)". */
    function elementPath(node) {
        const segments = [];
        for (let current = node; current && current.kind !== 'section'; current = current.parent) segments.unshift(current);
        let keywords = '';
        let tags = '';
        for (const segment of segments) {
            if (segment.kind === 'item') {
                keywords += `[${segment.index}]`;
                tags += `[${segment.index}]`;
            } else {
                const separator = keywords ? '.' : '';
                keywords += separator + (/^[A-Za-z0-9]+$/.test(segment.el.keyword) ? segment.el.keyword : segment.el.tag);
                tags += separator + segment.el.tag;
            }
        }
        return {keywords, tags};
    }

    const elementValues = (el) => (el.kind === 'sequence' || el.kind === 'pixel-data' ? [] : el.values);

    // ---------------------------------------------------------------------
    // Series and instances
    // ---------------------------------------------------------------------

    function initialPosition() {
        const params = new URLSearchParams(window.location.search);
        const seriesIndex = config.series.findIndex((series) => series.id === params.get('current'));
        return {seriesIndex: Math.max(0, seriesIndex), instanceId: params.get('instance')};
    }

    const currentSeries = () => config.series[state.seriesIndex];
    const currentListing = () => (currentSeries() ? state.listings.get(currentSeries().id) : undefined);
    const currentInstances = () => (currentListing()?.status === 'ok' ? currentListing().instances : []);
    const currentInstance = () => currentInstances()[state.index];
    const currentResult = () => (currentInstance() ? state.results.get(currentInstance().id) : undefined);
    const currentTree = () => (currentResult()?.status === 'ok' ? currentResult().tree : undefined);

    async function fetchJson(url) {
        const response = await fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
        if (response.status === 503) throw new Error(t('orthancUnavailable'));
        if (!response.ok) throw new Error(t('loadFailed', {status: response.status}));
        return response.json();
    }

    function listInstances(series) {
        if (!series || state.listings.has(series.id)) return;
        state.listings.set(series.id, {status: 'loading'});
        fetchJson(config.instancesUrl.replace(config.seriesPlaceholder, encodeURIComponent(series.id)))
            .then(({instances}) => ({status: 'ok', instances}))
            .catch((error) => ({status: 'failed', message: error.message}))
            .then((listing) => {
                state.listings.set(series.id, listing);
                if (series !== currentSeries()) {
                    renderNavigation();
                    return;
                }
                const pending = listing.status === 'ok' ? listing.instances.findIndex((instance) => instance.id === state.pendingInstance) : -1;
                state.pendingInstance = undefined;
                selectInstance(Math.max(0, pending));
            });
    }

    function load(instance) {
        if (!instance || state.results.has(instance.id)) return;
        state.results.set(instance.id, {status: 'loading'});
        const url = config.instanceUrl
            .replace(config.seriesPlaceholder, encodeURIComponent(currentSeries().id))
            .replace(config.instancePlaceholder, encodeURIComponent(instance.id));
        fetchJson(url)
            .then((header) => ({status: 'ok', header, tree: buildTree(header)}))
            .catch((error) => ({status: 'failed', message: error.message}))
            .then((result) => {
                state.results.set(instance.id, result);
                evict();
                renderNavigation();
                if (instance === currentInstance()) showInstance();
            });
    }

    function evict() {
        for (const [id, result] of state.results) {
            if (state.results.size <= MAX_CACHED) break;
            if (id !== currentInstance()?.id && result.status !== 'loading') state.results.delete(id);
        }
    }

    function selectSeries(seriesIndex) {
        if (!config.series.length) return;
        state.seriesIndex = Math.max(0, Math.min(config.series.length - 1, seriesIndex));
        const series = currentSeries();
        if (state.listings.get(series.id)?.status === 'failed') state.listings.delete(series.id);
        // Its first instance, once listed: listInstances selects it.
        listInstances(series);
        selectInstance(0);
    }

    function selectInstance(index) {
        const instances = currentInstances();
        state.index = Math.max(0, Math.min(instances.length - 1, index));
        const instance = currentInstance();
        if (currentListing()?.status === 'ok') {
            const url = new URL(window.location.href);
            if (config.series.length > 1) url.searchParams.set('current', currentSeries().id);
            if (instance) url.searchParams.set('instance', instance.id);
            else url.searchParams.delete('instance');
            window.history.replaceState(null, '', url);
        }
        if (instance) {
            if (currentResult()?.status === 'failed') state.results.delete(instance.id);
            // The next instance too, so that stepping through a series feels instant.
            load(instance);
            load(instances[state.index + 1]);
        }
        renderNavigation();
        ui.instances.querySelector('[aria-current="true"]')?.scrollIntoView({block: 'nearest'});
        showInstance();
    }

    function renderNavigation() {
        const listing = currentListing();
        const total = currentInstances().length;
        ui.position.textContent = listing?.status !== 'ok' ? '…' : total ? `${(state.index + 1).toLocaleString()} / ${total.toLocaleString()}` : t('noInstance');
        ui.prev.disabled = state.index <= 0;
        ui.next.disabled = state.index >= total - 1;

        const seriesTotal = config.series.length;
        ui.seriesNav.hidden = seriesTotal < 2;
        ui.seriesPosition.textContent = `${(state.seriesIndex + 1).toLocaleString()} / ${seriesTotal.toLocaleString()}`;
        ui.seriesPrev.disabled = state.seriesIndex <= 0;
        ui.seriesNext.disabled = state.seriesIndex >= seriesTotal - 1;
        ui.seriesTitle.textContent = currentSeries()?.label || '';

        // The series of the page, the current one unfolded on its instances.
        ui.instances.replaceChildren(...config.series.flatMap((series, seriesIndex) => {
            const current = seriesIndex === state.seriesIndex;
            const seriesListing = state.listings.get(series.id);
            const heading = h('button', {
                type: 'button',
                class: `sticky top-0 z-10 flex w-full items-center gap-1.5 border-b border-white/5 px-2 py-1.5 text-left text-xs font-semibold backdrop-blur transition ${current ? 'bg-slate-900/90 text-white' : 'bg-slate-900/90 text-slate-300 hover:bg-slate-800/90'}`,
                'aria-expanded': String(current),
                title: series.label,
                // The current series again only to list its instances anew after a failure.
                onclick: () => (!current || seriesListing?.status === 'failed') && selectSeries(seriesIndex),
            },
            h('span', {class: `inline-block w-3 flex-none text-[9px] text-slate-500 transition-transform ${current ? 'rotate-90' : ''}`}, '▶'),
            h('span', {class: 'min-w-0 flex-1 truncate'}, series.label),
            seriesListing?.status === 'ok' && h('span', {class: 'flex-none font-normal tabular-nums text-slate-500'}, seriesListing.instances.length.toLocaleString()));
            if (!current) return [heading];
            if (seriesListing?.status !== 'ok') {
                const text = seriesListing?.status === 'failed' ? seriesListing.message : t('loading');
                return [heading, h('p', {class: 'px-3 py-1.5 pl-7 text-xs text-slate-500'}, text)];
            }
            return [heading, ...seriesListing.instances.map((instance, index) => {
                const result = state.results.get(instance.id);
                const selected = index === state.index;
                const header = result?.header;
                const dot =
                    result?.status === 'loading' ? 'bg-sky-400 animate-pulse'
                    : result?.status === 'failed' || header?.error ? 'bg-rose-400'
                    : header?.warnings.length ? 'bg-amber-400'
                    : result ? 'bg-emerald-400/70'
                    : 'bg-transparent';
                return h('button', {
                    type: 'button',
                    class: `flex w-full items-center gap-2 py-1 pl-6 pr-3 text-left text-xs transition ${selected ? 'bg-sky-500/20 text-sky-100' : 'text-slate-300 hover:bg-white/5'}`,
                    'aria-current': selected ? 'true' : undefined,
                    title: instance.id,
                    onclick: () => selectInstance(index),
                }, h('span', {class: `h-1.5 w-1.5 flex-none rounded-full ${dot}`}), h('span', {class: 'truncate'}, instance.label));
            })];
        }));
    }

    function showInstance() {
        const instance = currentInstance();
        const series = currentSeries();
        if (series) document.title = t('pageTitle', {instance: instance ? `${series.label} · ${instance.label}` : series.label});
        const tree = currentTree();
        for (const control of [ui.filter, ui.expandAll, ui.collapseAll]) control.disabled = !tree;
        applyFilter();
        renderSummary();
        renderRows();
        renderDetails();
    }

    // ---------------------------------------------------------------------
    // Summary
    // ---------------------------------------------------------------------

    function renderSummary() {
        const result = currentResult();
        const header = result?.header;
        if (!header) {
            fill(ui.summary, h('span', {class: 'text-slate-500'}, result?.status === 'failed' ? t('notLoaded') : t('loading')));
            return;
        }
        const text = (tag) => {
            const el = header.dataset.find((e) => e.tag === tag) || header.meta.find((e) => e.tag === tag);
            return el && el.kind === 'text' ? el.values.filter(Boolean).join('\\') || undefined : undefined;
        };
        const date = (value) => (value && /^\d{8}$/.test(value) ? `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6)}` : value);
        const sopClass = header.dataset.find((e) => e.tag === '(0008,0016)') || header.meta.find((e) => e.tag === '(0002,0002)');
        const ts = header.transferSyntax;
        const facts = [
            {label: t('file'), value: formatBytes(header.fileSize)},
            ts && {label: t('transferSyntax'), value: `${ts.name || ts.uid}${ts.guessed ? ` ${t('detected')}` : ''}`, title: ts.uid},
            {label: t('modality'), value: text('(0008,0060)')},
            sopClass && {label: t('sopClass'), value: sopClass.annotation || sopClass.values[0], title: sopClass.values[0]},
            {label: t('patient'), value: [text('(0010,0010)'), text('(0010,0020)')].filter(Boolean).join(' · ') || undefined},
            {label: t('studyDate'), value: date(text('(0008,0020)'))},
            {label: t('charset'), value: text('(0008,0005)')},
        ].filter((fact) => fact && fact.value);

        fill(ui.summary, 
            h('div', {class: 'flex flex-wrap gap-x-4 gap-y-1'},
                facts.map((fact) => h('span', {class: 'min-w-0 text-slate-200', title: fact.title},
                    h('span', {class: 'mr-1.5 text-[10px] font-semibold uppercase tracking-wide text-slate-500'}, fact.label), fact.value))),
            header.error && h('div', {class: 'mt-2 rounded-md border border-rose-400/30 bg-rose-500/10 px-2 py-1 text-rose-200', role: 'alert'},
                h('strong', {}, `${t('parsingStopped')} `), header.error),
            header.warnings.length > 0 && h('details', {class: 'mt-2 rounded-md border border-amber-400/30 bg-amber-500/10 px-2 py-1 text-amber-200'},
                h('summary', {class: 'cursor-pointer'}, tn('warnings', header.warnings.length)),
                h('ul', {class: 'mt-1 list-disc pl-5'}, header.warnings.map((warning) => h('li', {}, warning)))),
        );
    }

    // ---------------------------------------------------------------------
    // Table
    // ---------------------------------------------------------------------

    function applyFilter() {
        state.terms = state.query.toLowerCase().split(/\s+/).filter(Boolean);
        const tree = currentTree();
        state.filter = tree ? filterTree(tree, state.terms) : undefined;
        ui.count.textContent = state.filter ? tn('matches', state.filter.matches.size) : t('filterShortcut');
    }

    function renderRows() {
        const tree = currentTree();
        const result = currentResult();
        state.rows = tree ? visibleRows(tree, state.filter) : [];
        const maxDepth = state.rows.reduce((max, row) => Math.max(max, row.depth), 0);
        ui.grid.style.setProperty('--tag-width', `${126 + maxDepth * INDENT}px`);
        ui.spacer.style.height = `${state.rows.length * ROW_HEIGHT}px`;

        let message = '';
        const listing = currentListing();
        if (listing?.status === 'failed') message = listing.message;
        else if (listing?.status !== 'ok') message = t('loading');
        else if (!listing.instances.length) message = t('seriesWithoutInstance');
        else if (result?.status === 'failed') message = result.message;
        else if (!tree) message = t('reading', {instance: currentInstance().label});
        else if (!state.rows.length) message = t('noMatch');
        ui.message.textContent = message;
        ui.message.classList.toggle('hidden', !message);
        paint();
    }

    let paintPending = false;
    function schedulePaint() {
        if (paintPending) return;
        paintPending = true;
        requestAnimationFrame(() => {
            paintPending = false;
            paint();
        });
    }

    function paint() {
        const top = ui.viewport.scrollTop;
        const start = Math.max(0, Math.floor(top / ROW_HEIGHT) - OVERSCAN);
        const end = Math.min(state.rows.length, Math.ceil((top + ui.viewport.clientHeight) / ROW_HEIGHT) + OVERSCAN);
        ui.spacer.replaceChildren(...state.rows.slice(start, end).map((row, i) => rowElement(row, start + i)));
    }

    function toggleButton(row) {
        if (!row.expandable) return h('span', {class: 'inline-block w-5 flex-none'});
        return h('button', {
            type: 'button',
            tabindex: '-1',
            'data-toggle': '',
            'aria-label': row.expanded ? t('collapse') : t('expand'),
            class: 'inline-flex h-5 w-5 flex-none items-center justify-center rounded text-slate-400 hover:bg-white/10 hover:text-white',
        }, h('span', {class: `inline-block text-[10px] transition-transform ${row.expanded ? 'rotate-90' : ''}`}, '▶'));
    }

    function rowElement(row, index) {
        const node = row.node;
        const selected = node.key === state.selectedKey;
        const context = state.filter && !row.match && node.kind === 'element';
        const attrs = {
            role: 'row',
            'data-index': index,
            'aria-level': row.depth + 1,
            'aria-expanded': row.expandable ? String(row.expanded) : undefined,
            'aria-selected': String(selected),
            style: `top: ${index * ROW_HEIGHT}px; height: ${ROW_HEIGHT}px`,
            class: [
                'absolute inset-x-0 cursor-default select-none px-3 text-[13px]',
                node.kind === 'section' ? 'flex items-center gap-2 border-b border-white/5 bg-white/[0.03]' : 'grid grid-cols-[var(--tag-width)_minmax(6rem,16rem)_3rem_minmax(0,1fr)] items-center',
                selected ? 'bg-sky-500/20 ring-1 ring-inset ring-sky-400/40' : 'hover:bg-white/5',
                context ? 'opacity-50' : '',
            ].join(' '),
        };

        if (node.kind === 'section') {
            return h('div', attrs, toggleButton(row), h('span', {class: 'font-semibold text-slate-100'}, node.title),
                h('span', {class: 'text-xs text-slate-500'}, tn('elementsCount', node.children.length)));
        }
        const indent = `padding-left: ${row.depth * INDENT}px`;
        if (node.kind === 'item') {
            return h('div', attrs,
                h('div', {class: 'flex items-center gap-0.5 text-slate-300', style: indent}, toggleButton(row), t('item', {number: node.index + 1})),
                h('div', {class: 'text-xs text-slate-500'}, tn('elementsCount', node.children.length)),
                h('div'), h('div'));
        }

        const el = node.el;
        const isPrivate = el.keyword.startsWith('[');
        const vrClass = [
            'inline-block rounded px-1 font-mono text-[11px] leading-4',
            el.vr === 'SQ' ? 'bg-violet-500/20 text-violet-200' : 'bg-white/10 text-slate-300',
            el.vrSource === 'implicit' ? 'border border-dashed border-slate-400/60' : 'border border-transparent',
            el.encodedVr ? 'underline decoration-dotted underline-offset-2' : '',
        ].join(' ');
        let value;
        if (el.kind === 'empty') value = h('span', {class: 'text-slate-600'}, t('empty'));
        else if (el.kind === 'sequence' || el.kind === 'pixel-data') value = h('span', {class: 'text-slate-400'}, node.value);
        else value = h('span', {class: 'font-mono text-xs text-slate-100'}, highlight(node.value));

        return h('div', attrs,
            h('div', {class: 'flex items-center gap-0.5 font-mono text-xs text-slate-400', style: indent}, toggleButton(row), h('span', {}, highlight(el.tag))),
            h('div', {
                class: `truncate pr-2 ${isPrivate ? 'italic text-amber-200/80' : 'text-slate-200'} ${el.retired ? 'line-through decoration-slate-500' : ''}`,
                title: el.retired ? t('retiredName', {name: el.name}) : el.name,
            }, highlight(state.showNames ? el.name : el.keyword || t('unknown'))),
            h('div', {}, h('span', {class: vrClass, title: vrTitle(el)}, el.vr)),
            h('div', {class: 'truncate', title: node.value.length > 80 ? node.value : undefined},
                value, el.annotation && h('span', {class: 'ml-2 text-xs text-sky-300/80'}, highlight(el.annotation))),
        );
    }

    function toggle(row) {
        if (row && row.expandable) {
            state.overrides.set(row.node.key, !row.expanded);
            renderRows();
        }
    }

    function selectRow(index) {
        const row = state.rows[Math.max(0, Math.min(state.rows.length - 1, index))];
        if (!row) return;
        state.selectedKey = row.node.key;
        const top = state.rows.indexOf(row) * ROW_HEIGHT;
        if (top < ui.viewport.scrollTop) ui.viewport.scrollTop = top;
        else if (top + ROW_HEIGHT > ui.viewport.scrollTop + ui.viewport.clientHeight) ui.viewport.scrollTop = top + ROW_HEIGHT - ui.viewport.clientHeight;
        paint();
        renderDetails();
    }

    const selectedIndex = () => state.rows.findIndex((row) => row.node.key === state.selectedKey);

    function onTableKeydown(event) {
        if (event.altKey || event.ctrlKey || event.metaKey) return;
        const index = selectedIndex();
        const row = state.rows[index];
        const page = Math.max(1, Math.floor(ui.viewport.clientHeight / ROW_HEIGHT) - 1);
        switch (event.key) {
            case 'ArrowDown':
                selectRow(index + 1);
                break;
            case 'ArrowUp':
                selectRow(index < 0 ? 0 : index - 1);
                break;
            case 'PageDown':
                selectRow(index + page);
                break;
            case 'PageUp':
                selectRow(index - page);
                break;
            case 'Home':
                selectRow(0);
                break;
            case 'End':
                selectRow(state.rows.length - 1);
                break;
            case 'ArrowRight':
                if (!row) selectRow(0);
                else if (row.expandable && !row.expanded) toggle(row);
                else if (row.expanded) selectRow(index + 1);
                break;
            case 'ArrowLeft':
                if (!row) selectRow(0);
                else if (row.expandable && row.expanded) toggle(row);
                else if (row.node.parent) {
                    const parentIndex = state.rows.findIndex((r) => r.node === row.node.parent);
                    if (parentIndex >= 0) selectRow(parentIndex);
                }
                break;
            case 'Enter':
            case ' ':
                toggle(row);
                break;
            default:
                return;
        }
        event.preventDefault();
    }

    // ---------------------------------------------------------------------
    // Details panel
    // ---------------------------------------------------------------------

    const kbd = (key) => h('kbd', {class: 'rounded border border-white/15 bg-white/5 px-1 font-mono text-[11px]'}, key);
    const sectionTitle = (title, ...extra) => h('div', {class: 'mb-1.5 mt-4 flex items-center justify-between gap-2'},
        h('h3', {class: 'text-[11px] font-semibold uppercase tracking-wide text-slate-400'}, title), ...extra);
    const definitions = (pairs) => h('dl', {class: 'grid grid-cols-[5.5rem_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs'},
        pairs.filter(Boolean).flatMap(([term, definition, mono]) => [
            h('dt', {class: 'text-slate-500'}, term),
            h('dd', {class: `break-words text-slate-200 ${mono ? 'font-mono' : ''}`}, definition),
        ]));

    function renderDetails() {
        const tree = currentTree();
        const node = tree && state.selectedKey ? tree.byKey.get(state.selectedKey) : undefined;
        if (!node) {
            fill(ui.details, 
                h('p', {class: 'text-slate-400'}, t('selectTag')),
                h('ul', {class: 'mt-3 space-y-1.5 text-xs text-slate-400'},
                    h('li', {}, kbd('↑'), ' ', kbd('↓'), ` ${t('hintMove')}`),
                    h('li', {}, kbd('←'), ' ', kbd('→'), ` ${t('hintToggle')}`),
                    h('li', {}, kbd('Ctrl'), '+', kbd('F'), ` ${t('hintOr')} `, kbd('/'), ` ${t('hintFilter')}`),
                    h('li', {}, kbd('Ctrl'), '+', kbd('C'), ` ${t('hintCopy')}`),
                    h('li', {}, kbd('Alt'), '+', kbd('↑'), ' ', kbd('↓'), ` ${t('hintInstances')}`),
                    config.series.length > 1 && h('li', {}, kbd('Alt'), '+', kbd('Shift'), '+', kbd('↑'), ' ', kbd('↓'), ` ${t('hintSeries')}`)),
            );
            return;
        }
        if (node.kind === 'section') {
            fill(ui.details, h('h2', {class: 'text-base font-semibold text-white'}, node.title),
                h('p', {class: 'text-xs text-slate-400'}, tn('topLevelElements', node.children.length)));
            return;
        }
        if (node.kind === 'item') {
            const sequence = node.parent;
            fill(ui.details, 
                h('h2', {class: 'text-base font-semibold text-white'}, `${t('item', {number: node.index + 1})} `,
                    h('span', {class: 'text-slate-400'}, t('itemOf', {count: sequence.children.length.toLocaleString()}))),
                h('p', {class: 'text-xs text-slate-400'}, t('itemIn', {sequence: sequence.el.keyword || sequence.el.tag})),
                sectionTitle(t('itemSection')),
                definitions([
                    [t('elements'), node.children.length.toLocaleString()],
                    [t('length'), node.item.undefinedLength ? t('undefinedLength') : t('definedLength')],
                    [t('offset'), formatOffset(node.item.offset), true],
                    [t('path'), `${elementPath(sequence).keywords}[${node.index}]`, true],
                ]),
            );
            return;
        }

        const el = node.el;
        const values = elementValues(el);
        const path = elementPath(node);
        const isPrivate = el.private || el.keyword.startsWith('[');
        const badge = (text, classes) => h('span', {class: `rounded px-1.5 text-[10px] font-semibold uppercase ${classes}`}, text);

        let valueSection;
        if (el.kind === 'empty') valueSection = h('p', {class: 'text-xs text-slate-500'}, t('empty'));
        else if (el.kind === 'sequence') valueSection = h('p', {class: 'text-xs text-slate-200'}, tn('items', el.valueCount));
        else if (el.kind === 'pixel-data') {
            valueSection = h('p', {class: 'text-xs text-slate-200'}, t(el.undefinedLength ? 'encapsulatedPixelData' : 'nativePixelData'));
        } else {
            valueSection = [
                values.length > 0 && h('ol', {class: `space-y-1 text-xs ${values.length > 1 ? 'list-decimal pl-6 marker:text-slate-500' : ''}`},
                    values.map((value, i) => {
                        const uidName = el.uidNames ? el.uidNames[i] : null;
                        return h('li', {},
                            h('button', {
                                type: 'button',
                                title: t('clickToCopy'),
                                class: 'break-all rounded px-1 text-left font-mono text-slate-100 hover:bg-white/10',
                                onclick: async (event) => {
                                    const button = event.currentTarget;
                                    if (await copyText(value)) {
                                        button.classList.add('bg-emerald-500/20');
                                        setTimeout(() => button.classList.remove('bg-emerald-500/20'), 600);
                                    }
                                },
                            }, value === '' ? h('span', {class: 'text-slate-500'}, t('empty')) : value),
                            uidName && h('div', {class: 'pl-1 text-sky-300/80'}, uidName));
                    })),
                el.valueCount > values.length && el.kind !== 'bytes' &&
                    h('p', {class: 'mt-1 text-xs text-slate-500'}, t('firstValues', {shown: values.length.toLocaleString(), count: el.valueCount.toLocaleString()})),
                el.kind === 'bytes' && values.length > 0 && h('p', {class: 'mt-1 text-xs text-slate-500'}, t('shownAsText')),
                el.kind === 'bytes' && el.hex && hexDump(el),
            ];
        }

        fill(ui.details, 
            h('div', {class: 'flex flex-wrap items-center gap-1.5'},
                h('span', {class: 'font-mono text-xs text-slate-400'}, el.tag),
                h('span', {class: 'rounded bg-white/10 px-1 font-mono text-[11px] text-slate-300'}, el.vr),
                el.retired && badge(t('retired'), 'bg-slate-500/30 text-slate-300'),
                isPrivate && badge(t('private'), 'bg-amber-500/20 text-amber-200')),
            h('h2', {class: `mt-1 break-words text-base font-semibold ${isPrivate ? 'italic text-amber-100' : 'text-white'}`}, el.keyword || t('unknownTag')),
            h('p', {class: 'text-xs text-slate-400'}, el.name),

            sectionTitle(values.length > 1 ? `${t('value')} (${tn('values', values.length)})` : t('value'), values.length > 0 && copyButton(values.join('\\'))),
            valueSection,

            sectionTitle(t('element')),
            definitions([
                [t('vr'), vrDescription(el)],
                el.dictVm && [t('vm'), t('vmDictionary', {vm: el.vm ?? '—', dictionary: el.dictVm})],
                [t('length'), formatLength(el.length, el.undefinedLength)],
                [t('offset'), formatOffset(el.offset), true],
                el.creator && [t('creator'), el.creator, true],
            ]),

            sectionTitle(t('path')),
            [path.keywords, path.tags].map((text) => h('div', {class: 'mb-1 flex items-start justify-between gap-2'},
                h('code', {class: 'break-all font-mono text-xs text-slate-200'}, text), copyButton(text))),
        );
    }

    function hexDump(el) {
        const bytes = el.hex.match(/../g) || [];
        const lines = [];
        for (let i = 0; i < bytes.length; i += 16) {
            const chunk = bytes.slice(i, i + 16);
            const ascii = chunk.map((b) => {
                const code = parseInt(b, 16);
                return code >= 0x20 && code < 0x7f ? String.fromCharCode(code) : '.';
            }).join('');
            lines.push(`${i.toString(16).padStart(6, '0')}  ${chunk.join(' ').padEnd(47, ' ')}  ${ascii}`);
        }
        const shown = bytes.length;
        return [
            h('pre', {class: 'mt-2 overflow-x-auto rounded-md bg-black/30 p-2 font-mono text-[11px] leading-4 text-slate-300'}, lines.join('\n')),
            el.length > shown && h('p', {class: 'mt-1 text-xs text-slate-500'}, t('firstBytes', {shown: formatBytes(shown), total: formatBytes(el.length)})),
        ];
    }

    // ---------------------------------------------------------------------
    // Controls
    // ---------------------------------------------------------------------

    function renderNameToggle() {
        for (const [button, active] of [[ui.showKeyword, !state.showNames], [ui.showName, state.showNames]]) {
            button.setAttribute('aria-pressed', String(active));
            button.classList.toggle('bg-sky-500/20', active);
            button.classList.toggle('text-sky-200', active);
            button.classList.toggle('text-slate-300', !active);
        }
        ui.nameHeader.textContent = state.showNames ? t('name') : t('keyword');
    }

    let filterTimer;
    ui.filter.addEventListener('input', () => {
        clearTimeout(filterTimer);
        const run = () => {
            state.query = ui.filter.value;
            applyFilter();
            ui.viewport.scrollTop = 0;
            renderRows();
        };
        // Debounce filtering of big headers.
        if ((currentTree()?.nodeCount || 0) > 5000) filterTimer = setTimeout(run, 150);
        else run();
    });

    ui.filter.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
            ui.filter.value = '';
            ui.filter.dispatchEvent(new Event('input'));
            ui.viewport.focus();
        } else if (event.key === 'Enter' || event.key === 'ArrowDown') {
            event.preventDefault();
            clearTimeout(filterTimer);
            state.query = ui.filter.value;
            applyFilter();
            renderRows();
            const tree = currentTree();
            const first = tree && state.filter ? tree.elements.find((node) => state.filter.matches.has(node)) : undefined;
            if (first) selectRow(state.rows.findIndex((row) => row.node === first));
            ui.viewport.focus();
        }
    });

    ui.expandAll.addEventListener('click', () => {
        state.overrides.clear();
        state.expandMode = 'all';
        renderRows();
    });
    ui.collapseAll.addEventListener('click', () => {
        state.overrides.clear();
        state.expandMode = 'none';
        renderRows();
    });
    ui.showKeyword.addEventListener('click', () => {
        state.showNames = false;
        renderNameToggle();
        paint();
    });
    ui.showName.addEventListener('click', () => {
        state.showNames = true;
        renderNameToggle();
        paint();
    });
    ui.prev.addEventListener('click', () => selectInstance(state.index - 1));
    ui.next.addEventListener('click', () => selectInstance(state.index + 1));
    ui.seriesPrev.addEventListener('click', () => selectSeries(state.seriesIndex - 1));
    ui.seriesNext.addEventListener('click', () => selectSeries(state.seriesIndex + 1));

    ui.viewport.addEventListener('scroll', schedulePaint);
    window.addEventListener('resize', schedulePaint);
    ui.viewport.addEventListener('keydown', onTableKeydown);
    ui.viewport.addEventListener('click', (event) => {
        const rowNode = event.target.closest('[data-index]');
        if (!rowNode) return;
        const index = Number(rowNode.dataset.index);
        if (event.target.closest('[data-toggle]')) {
            state.selectedKey = state.rows[index].node.key;
            toggle(state.rows[index]);
            renderDetails();
        } else {
            selectRow(index);
        }
        ui.viewport.focus();
    });
    ui.viewport.addEventListener('dblclick', (event) => {
        const rowNode = event.target.closest('[data-index]');
        if (rowNode && !event.target.closest('[data-toggle]')) toggle(state.rows[Number(rowNode.dataset.index)]);
    });

    window.addEventListener('keydown', (event) => {
        const mod = event.ctrlKey || event.metaKey;
        const inInput = event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement;
        if ((mod && event.key === 'f') || (event.key === '/' && !inInput)) {
            if (!currentTree()) return;
            event.preventDefault();
            ui.filter.focus();
            ui.filter.select();
        } else if (event.altKey && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
            event.preventDefault();
            const step = event.key === 'ArrowDown' ? 1 : -1;
            if (event.shiftKey) selectSeries(state.seriesIndex + step);
            else selectInstance(state.index + step);
        } else if (mod && event.key === 'c' && !inInput && !window.getSelection()?.toString()) {
            const node = currentTree()?.byKey.get(state.selectedKey);
            if (node?.kind !== 'element') return;
            const values = elementValues(node.el);
            if (values.length) {
                event.preventDefault();
                copyText(values.join('\\'));
            }
        }
    });

    renderNameToggle();
    if (config.series.length) {
        listInstances(currentSeries());
        selectInstance(0);
    }
})();
