// The web upload of the album page (FEAT-01): the files chosen (a file picker, a folder picker, or a drop on the page) are
// sent in batches of at most `batchFiles` files or `batchBytes` bytes, `parallel` batches at once, all with the same
// X-Upload-ID. A batch lost on the network is sent again (3 tries, waiting longer each time); what the batches stored stays,
// even if the page closes. Once every batch has answered, the report is asked for (upload_finish) and shown.
// The configuration comes from <script type="application/json" id="upload-config"> (album_studies.html): URLs, limits and the
// texts in the language of the page. A static file rather than inline code: the way to a CSP without 'unsafe-inline'.
(() => {
    const configElement = document.getElementById('upload-config');
    if (!configElement) {
        return; // No Upload permission, or a frozen album: no upload on this page.
    }
    const config = JSON.parse(configElement.textContent);
    const text = config.text;
    const RETRIES = 3;

    const dropZone = document.getElementById('drop-zone');
    const inputs = ['drop-dicom-input', 'file-dicom-input', 'dir-dicom-input'].map((id) => document.getElementById(id)).filter(Boolean);
    const menu = document.getElementById('upload-files-button');
    const progressBox = document.getElementById('progress-container');
    const progressBar = document.getElementById('progress-bar');
    const progressText = document.getElementById('progress-text');
    const progressLabel = document.getElementById('progress-label-text');
    const spinner = document.getElementById('progress-spinner');
    const actionButton = document.getElementById('progress-action-button');
    const result = document.getElementById('upload-result');
    const csrfToken = document.querySelector('#uploadForm [name=csrfmiddlewaretoken]')?.value;

    // The upload in progress, or null: one at a time per page.
    let upload = null;
    // The files of the last upload, and those that failed (network or server), for "Retry".
    let lastFiles = [];
    let retryFiles = [];

    const url = (template, uploadId) => template.replace('00000000-0000-0000-0000-000000000000', uploadId);

    function setProgress(percent) {
        percent = Math.max(0, Math.min(100, percent));
        progressBar.style.width = `${percent}%`;
        progressText.textContent = `${Math.round(percent)}%`;
    }

    function showProgress(label) {
        result.style.display = 'none';
        progressBox.style.display = 'block';
        spinner.classList.add('animate-spin');
        progressLabel.textContent = ` ${label}`;
        actionButton.textContent = text.cancel;
        actionButton.onclick = cancel;
        setProgress(0);
    }

    function showMessage(message) {
        spinner.classList.remove('animate-spin');
        progressLabel.textContent = ` ${message}`;
        actionButton.textContent = text.close;
        actionButton.onclick = () => { progressBox.style.display = 'none'; };
    }

    // Batches of at most batchFiles files and batchBytes bytes; a file larger than batchBytes is a batch of its own.
    function batchesOf(files) {
        const batches = [];
        let current = [];
        let bytes = 0;
        for (const file of files) {
            if (current.length && (current.length >= config.batchFiles || bytes + file.size > config.batchBytes)) {
                batches.push(current);
                current = [];
                bytes = 0;
            }
            current.push(file);
            bytes += file.size;
        }
        if (current.length) {
            batches.push(current);
        }
        return batches;
    }

    // One batch, sent with XMLHttpRequest for its upload progress. Resolves with the JSON answer, or rejects with
    // {retry: bool, status, message}: a network error or a 502/504 can be retried, a 4xx or a 503 (Orthanc down) not.
    function send(batch, index, count) {
        return new Promise((resolve, reject) => {
            const data = new FormData();
            for (const file of batch.files) {
                data.append('file-dicom-input', file, file.webkitRelativePath || file.name);
            }
            const request = new XMLHttpRequest();
            batch.request = request;
            request.open('POST', `${config.uploadUrl}?source=file`);
            request.setRequestHeader('X-CSRFToken', csrfToken);
            request.setRequestHeader('X-Upload-ID', upload.id);
            request.setRequestHeader('X-Upload-Batch', `${index + 1}/${count}`);
            request.upload.onprogress = (event) => {
                if (event.lengthComputable) {
                    batch.sent = event.loaded / event.total * batch.bytes;
                    render();
                }
            };
            request.onload = () => {
                batch.sent = batch.bytes;
                if (request.status === 204) {
                    resolve({cancelled: true, failures: []});
                } else if (request.status >= 200 && request.status < 300) {
                    resolve(JSON.parse(request.responseText));
                } else {
                    reject({retry: request.status === 502 || request.status === 504, status: request.status, message: request.responseText});
                }
            };
            request.onerror = () => reject({retry: true, status: 0});
            request.onabort = () => reject({retry: false, status: 0, aborted: true});
            request.send(data);
        });
    }

    async function sendWithRetries(batch, index, count) {
        for (let attempt = 0; ; attempt++) {
            try {
                return await send(batch, index, count);
            } catch (error) {
                if (!error.retry || attempt + 1 >= RETRIES || upload.cancelled) {
                    throw error;
                }
                batch.sent = 0;
                await new Promise((wait) => setTimeout(wait, 1000 * 2 ** attempt));
            }
        }
    }

    // The bar: half the bytes sent, half the files the server processed among those it received (weighted by the share sent, as
    // the server only counts the files, ZIP members included, of the batches it received).
    function render() {
        if (!upload) {
            return;
        }
        const sent = upload.batches.reduce((total, batch) => total + batch.sent, 0);
        const sentRatio = upload.bytes ? sent / upload.bytes : 1;
        const processedRatio = upload.server.total ? upload.server.processed / upload.server.total : 0;
        upload.percent = Math.max(upload.percent, (sentRatio + processedRatio * sentRatio) / 2 * 100);
        setProgress(upload.percent);
        progressLabel.textContent = ` ${sentRatio < 1 ? text.uploading : text.processing}`;
    }

    async function poll() {
        if (!upload) {
            return;
        }
        try {
            const response = await fetch(url(config.progressUrl, upload.id), {credentials: 'same-origin'});
            if (response.ok) {
                upload.server = await response.json();
                render();
            }
        } catch (error) {
            console.debug('Upload progress polling failed:', error);
        }
    }

    async function start(files) {
        if (upload) {
            return; // Anti double submission: the current upload goes on.
        }
        files = [...files];
        if (!files.length) {
            return;
        }
        if (!config.batching && files.length > config.maxFiles) {
            showProgress('');
            showMessage(text.tooManyFiles.replace('{count}', files.length).replace('{max}', config.maxFiles));
            progressText.textContent = text.limitReached;
            return;
        }
        lastFiles = files;
        retryFiles = [];
        const batches = (config.batching ? batchesOf(files) : [files]).map((batchFiles) => ({
            files: batchFiles, bytes: batchFiles.reduce((total, file) => total + file.size, 0), sent: 0, request: null,
        }));
        upload = {
            id: crypto.randomUUID(), batches, bytes: batches.reduce((total, batch) => total + batch.bytes, 0),
            server: {total: 0, processed: 0}, percent: 0, cancelled: false, fatal: null,
        };
        showProgress(text.uploading);
        const timer = setInterval(poll, 1000);

        // `parallel` workers take the next batch from the queue until it is empty, the upload cancelled or Orthanc down.
        let next = 0;
        const worker = async () => {
            while (next < batches.length && !upload.cancelled && !upload.fatal) {
                const index = next++;
                const batch = batches[index];
                try {
                    const answer = await sendWithRetries(batch, index, batches.length);
                    for (const failure of answer.failures || []) {
                        if (batch.files[failure.file] && !retryFiles.includes(batch.files[failure.file])) {
                            retryFiles.push(batch.files[failure.file]);
                        }
                    }
                } catch (error) {
                    if (error.aborted) {
                        continue;
                    }
                    retryFiles.push(...batch.files);
                    if (!error.retry) {
                        upload.fatal = error;
                    }
                }
            }
        };
        await Promise.all(Array.from({length: Math.min(config.parallel, batches.length)}, worker));
        clearInterval(timer);
        await finish();
    }

    async function finish() {
        const current = upload;
        let html = '';
        let status = 0;
        try {
            const response = await fetch(url(config.finishUrl, current.id), {
                method: 'POST', credentials: 'same-origin', headers: {'X-CSRFToken': csrfToken},
            });
            status = response.status;
            html = response.status === 200 ? await response.text() : '';
        } catch (error) {
            console.error('Unable to finish the upload:', error);
        }
        upload = null;
        progressBox.style.display = 'none';
        if (current.cancelled || status === 204 && !current.fatal) {
            result.style.display = 'none';
        } else {
            // A batch refused or Orthanc down: its answer (e.g. 503, DICOM server unavailable) comes before the report.
            result.innerHTML = (current.fatal && current.fatal.message ? current.fatal.message : '') + html;
            result.style.display = 'block';
            htmx.process(result);
        }
        htmx.trigger(document.body, 'refreshStudies');
    }

    async function cancel() {
        if (!upload || upload.cancelled) {
            return;
        }
        upload.cancelled = true;
        progressText.textContent = text.cancelling;
        try {
            const response = await fetch(config.cancelUrl, {
                method: 'POST', credentials: 'same-origin', headers: {'X-CSRFToken': csrfToken, 'X-Upload-ID': upload.id},
            });
            if (!response.ok) {
                throw new Error(String(response.status));
            }
        } catch (error) {
            console.error('Unable to cancel the upload:', error);
            upload.cancelled = false;
            progressText.textContent = text.cancelFailed;
            return;
        }
        // A batch still being sent is dropped (the server has not started it); one sent stops between two files on the server,
        // and those not started are never sent.
        for (const batch of upload.batches) {
            if (batch.request && batch.sent < batch.bytes) {
                batch.request.abort();
            }
        }
    }

    // The "Retry" of the report: the files that failed (on the network or on the server), else every file of the last upload.
    window.retryAllFiles = () => start(retryFiles.length ? retryFiles : lastFiles);
    window.cancelUpload = cancel;

    for (const input of inputs) {
        input.addEventListener('click', () => menu?.classList.add('hidden'));
        input.addEventListener('change', () => {
            const files = [...input.files];
            input.value = '';
            start(files);
        });
    }

    // A drop on the page: files and folders, read recursively.
    function readAllDirectoryEntries(directoryEntry) {
        const reader = directoryEntry.createReader();
        const entries = [];
        return new Promise((resolve, reject) => {
            const readNextBatch = () => reader.readEntries((batch) => {
                if (batch.length === 0) {
                    resolve(entries);
                    return;
                }
                entries.push(...batch);
                readNextBatch();
            }, reject);
            readNextBatch();
        });
    }

    async function collectDroppedFiles(entry) {
        if (entry.isFile) {
            return new Promise((resolve, reject) => entry.file((file) => resolve([file]), reject));
        }
        if (entry.isDirectory) {
            const children = await readAllDirectoryEntries(entry);
            return (await Promise.all(children.map(collectDroppedFiles))).flat();
        }
        return [];
    }

    const hasFiles = (event) => [...event.dataTransfer.items].some((item) => item.kind === 'file');

    dropZone?.addEventListener('drop', async (event) => {
        event.preventDefault();
        dropZone.classList.remove('drag-over');
        const entries = [...event.dataTransfer.items].filter((item) => item.kind === 'file').map((item) => item.webkitGetAsEntry()).filter(Boolean);
        try {
            start((await Promise.all(entries.map(collectDroppedFiles))).flat());
        } catch (error) {
            console.error('Unable to read dropped files:', error);
        }
    });
    dropZone?.addEventListener('dragover', (event) => {
        if (hasFiles(event)) {
            event.preventDefault();
            dropZone.classList.add('drag-over');
        }
    });
    dropZone?.addEventListener('dragleave', (event) => {
        if (!dropZone.contains(event.relatedTarget)) {
            dropZone.classList.remove('drag-over');
        }
    });
    // Outside the drop zone, a dropped file is neither opened by the browser nor uploaded.
    window.addEventListener('drop', (event) => {
        if (hasFiles(event)) {
            event.preventDefault();
        }
    });
    window.addEventListener('dragover', (event) => {
        if (hasFiles(event)) {
            event.preventDefault();
            if (!dropZone?.contains(event.target)) {
                event.dataTransfer.dropEffect = 'none';
            }
        }
    });

    // An upload this page no longer drives (closed, reloaded, or another tab): keep what it stored, or cancel it.
    document.addEventListener('click', async (event) => {
        const button = event.target.closest('[data-pending-upload]');
        if (!button) {
            return;
        }
        const notice = button.closest('[data-pending-upload-notice]');
        const uploadId = button.dataset.pendingUpload;
        if (button.dataset.action === 'cancel') {
            await fetch(config.cancelUrl, {method: 'POST', credentials: 'same-origin', headers: {'X-CSRFToken': csrfToken, 'X-Upload-ID': uploadId}});
        }
        const response = await fetch(url(config.finishUrl, uploadId), {method: 'POST', credentials: 'same-origin', headers: {'X-CSRFToken': csrfToken}});
        notice?.remove();
        if (response.status === 200) {
            result.innerHTML = await response.text();
            result.style.display = 'block';
            htmx.process(result);
        }
        htmx.trigger(document.body, 'refreshStudies');
    });
})();
