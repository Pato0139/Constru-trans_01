window.AppPageLifecycle = (() => {
    const pageLoadHandlers = new Map();
    let ready = document.readyState !== 'loading';
    let navigating = false;

    function runPageLoadHandlers() {
        pageLoadHandlers.forEach((once, handler) => {
            try {
                handler();
            } catch (error) {
                console.error('No se pudo inicializar una interacción de la página.', error);
            }
            if (once) pageLoadHandlers.delete(handler);
        });
    }

    document.addEventListener('DOMContentLoaded', () => {
        ready = true;
        runPageLoadHandlers();
    }, { once: true });

    document.addEventListener('app:page-loaded', () => {
        navigating = false;
        runPageLoadHandlers();
        if (window.AOS) window.AOS.refreshHard();
    });

    return {
        onPageLoad(handler, options = {}) {
            pageLoadHandlers.set(handler, options.once === true);
            if (ready && !navigating) runPageLoadHandlers();
        },
        beginNavigation() {
            navigating = true;
        },
        finishNavigation() {
            document.dispatchEvent(new Event('app:page-loaded'));
        }
    };
})();

window.AppAjaxNavigation = (() => {
    const contentSelector = '[data-ajax-content]';
    let loadedScripts = null;
    let activeRequest = null;
    let pageScopedListeners = [];

    // Caché ligera de prefetch al pasar el cursor por enlaces del menú (acelera cambio entre paneles)
    const PREFETCH_TTL_MS = 20000;
    const PREFETCH_MAX_ITEMS = 10;
    const prefetchCache = new Map();
    let prefetchTimer = null;

    function clearPrefetchCache() {
        prefetchCache.clear();
    }

    function getPrefetched(href) {
        const entry = prefetchCache.get(href);
        if (!entry) return null;
        if (Date.now() - entry.ts > PREFETCH_TTL_MS) {
            prefetchCache.delete(href);
            return null;
        }
        return entry;
    }

    function schedulePrefetch(link) {
        if (!link || link.target || link.hasAttribute('download') || link.closest('[data-bs-toggle]') ||
            link.classList.contains('confirm-logout') || link.href.endsWith('#')) return;
        const destination = new URL(link.href, window.location.href);
        if (!canNavigateTo(destination)) return;
        if (destination.href === window.location.href) return;
        if (getPrefetched(destination.href)) return;

        clearTimeout(prefetchTimer);
        prefetchTimer = setTimeout(() => {
            if (getPrefetched(destination.href)) return;
            fetch(destination.href, {
                method: 'GET',
                headers: { 'X-App-Navigation': 'true', 'X-App-Prefetch': 'true' },
                credentials: 'same-origin',
            }).then(async (res) => {
                if (!res.ok) return;
                const ct = res.headers.get('content-type') || '';
                if (!ct.includes('text/html') || res.headers.get('content-disposition')?.includes('attachment')) return;
                const html = await res.text();
                if (prefetchCache.size >= PREFETCH_MAX_ITEMS) {
                    const oldestKey = prefetchCache.keys().next().value;
                    if (oldestKey) prefetchCache.delete(oldestKey);
                }
                prefetchCache.set(destination.href, { html, finalUrl: res.url || destination.href, ts: Date.now() });
            }).catch(() => {});
        }, 90);
    }

    const listFilters = '#userTabsContent [id^="filter-"], form[data-preserve-list-filters] :is(input, select)[name]';

    function tableKey(element, index) {
        return element.id || element.tBodies[0]?.id || element.closest('[role="tabpanel"]')?.id || index;
    }

    function captureListState() {
        const content = document.querySelector(contentSelector);
        const $ = window.jQuery;
        if (!content || !$?.fn.dataTable) return null;

        const tables = new Map();
        content.querySelectorAll('table').forEach((element, index) => {
            if (!$.fn.dataTable.isDataTable(element)) return;
            const table = $(element).DataTable();
            tables.set(tableKey(element, index), {
                page: table.page.info(),
                order: table.order(),
                search: table.search(),
                columnSearch: table.columns().search().toArray()
            });
        });
        if (!tables.size) return null;

        return {
            tables,
            filters: new Map(Array.from(content.querySelectorAll(listFilters), (field) => [
                field.id || field.name, field.value
            ])),
            scrollY: window.scrollY
        };
    }

    function restoreListTables(content, state) {
        const $ = window.jQuery;
        content.querySelectorAll('table').forEach((element, index) => {
            const saved = state.tables.get(tableKey(element, index));
            if (!saved || saved.page.serverSide || !$.fn.dataTable.isDataTable(element)) return;
            const table = $(element).DataTable();
            table.page.len(saved.page.length).order(saved.order).search(saved.search);
            table.columns().every(function (column) {
                if (column < saved.columnSearch.length) this.search(saved.columnSearch[column]);
            });
            table.draw();
            const page = Math.min(saved.page.page, Math.max(0, table.page.info().pages - 1));
            if (page !== table.page()) table.page(page).draw('page');
        });
    }

    document.head.querySelectorAll('style').forEach((style) => {
        style.dataset.ajaxNavigationStyle = 'true';
    });

    const progressStyle = document.createElement('style');
    progressStyle.textContent = `
        @keyframes app-ajax-progress-slide {
            from { transform: translateX(-110%); }
            to { transform: translateX(440%); }
        }
        #app-ajax-progress {
            position: fixed;
            inset: 0 auto auto 0;
            z-index: 2000;
            width: 24%;
            height: 3px;
            background: var(--color-accent, #f5b942);
            animation: app-ajax-progress-slide 1.2s ease-in-out infinite;
        }
    `;
    document.head.appendChild(progressStyle);

    function setNavigationPending(pending) {
        let progress = document.getElementById('app-ajax-progress');
        if (pending && !progress) {
            progress = document.createElement('div');
            progress.id = 'app-ajax-progress';
            progress.setAttribute('role', 'progressbar');
            progress.setAttribute('aria-label', 'Cargando página');
            document.body.appendChild(progress);
        }
        if (progress) progress.hidden = !pending;
        document.querySelector(contentSelector)?.toggleAttribute('aria-busy', pending);
    }

    function canNavigateTo(url) {
        return url.origin === window.location.origin &&
            url.protocol.startsWith('http') &&
            !/^\/(?:login|logout|registro|password-reset|reset)(?:\/|$)/i.test(url.pathname) &&
            !url.pathname.match(/\.(?:pdf|xlsx?|csv|xml|zip|docx?|png|jpe?g)$/i);
    }

    function hasFileInput(form) {
        return form.querySelector('input[type="file"]') !== null;
    }

    function synchronizeNavigationChrome(nextDocument) {
        const currentSidebar = document.querySelector('.sidebar-custom');
        const nextSidebar = nextDocument.querySelector('.sidebar-custom');
        if (!currentSidebar || !nextSidebar) return;

        currentSidebar.querySelectorAll('a.nav-link-premium[href]').forEach((link) => {
            const nextLink = Array.from(nextSidebar.querySelectorAll('a.nav-link-premium[href]'))
                .find((candidate) => candidate.href === link.href);
            link.classList.toggle('active', Boolean(nextLink?.classList.contains('active')));
        });

        currentSidebar.querySelectorAll('button[data-bs-target]').forEach((button) => {
            const nextButton = nextSidebar.querySelector(button.dataset.bsTarget);
            if (!nextButton) return;
            button.classList.toggle('collapsed', nextButton.classList.contains('collapsed'));
            button.setAttribute('aria-expanded', nextButton.getAttribute('aria-expanded') || 'false');

            const panel = document.querySelector(button.dataset.bsTarget);
            const nextPanel = nextSidebar.querySelector(button.dataset.bsTarget);
            if (panel && nextPanel) panel.classList.toggle('show', nextPanel.classList.contains('show'));
        });

        const currentNotif = document.getElementById('navbarNotifDropdown');
        const nextNotif = nextDocument.getElementById('navbarNotifDropdown');
        if (currentNotif && nextNotif) {
            const currentBadge = currentNotif.querySelector('#navbarNotifBadge');
            const nextBadge = nextNotif.querySelector('#navbarNotifBadge');
            if (currentBadge && nextBadge) {
                currentBadge.className = nextBadge.className;
                currentBadge.textContent = nextBadge.textContent;
            }
            const currentHeaderBadge = currentNotif.querySelector('#navbarNotifHeaderBadge');
            const nextHeaderBadge = nextNotif.querySelector('#navbarNotifHeaderBadge');
            if (currentHeaderBadge && nextHeaderBadge) {
                currentHeaderBadge.className = nextHeaderBadge.className;
                currentHeaderBadge.textContent = nextHeaderBadge.textContent;
            }
            const currentList = currentNotif.querySelector('#navbarNotifList');
            const nextList = nextNotif.querySelector('#navbarNotifList');
            if (currentList && nextList) {
                currentList.innerHTML = nextList.innerHTML;
            }
        }
    }

    function synchronizeMessages(nextDocument) {
        const currentMessages = document.getElementById('django-messages-data');
        const nextMessages = nextDocument.getElementById('django-messages-data');
        if (nextMessages) {
            const replacement = nextMessages.cloneNode(true);
            if (currentMessages) currentMessages.replaceWith(replacement);
            else document.querySelector(contentSelector)?.before(replacement);
        } else {
            currentMessages?.remove();
        }
    }

    function waitForStylesheet(linkEl, timeoutMs = 450) {
        return new Promise((resolve) => {
            let done = false;
            const finish = () => {
                if (done) return;
                done = true;
                resolve();
            };
            linkEl.addEventListener('load', finish, { once: true });
            linkEl.addEventListener('error', finish, { once: true });
            window.setTimeout(finish, timeoutMs);
        });
    }

    async function synchronizeStyles(nextDocument) {
        const oldInlineStyles = Array.from(document.head.querySelectorAll('style[data-ajax-navigation-style]'));
        const newInlineStyles = [];
        nextDocument.head.querySelectorAll('style').forEach((style) => {
            const replacement = style.cloneNode(true);
            replacement.dataset.ajaxNavigationStyle = 'true';
            document.head.appendChild(replacement);
            newInlineStyles.push(replacement);
        });

        const currentStyles = new Map(
            Array.from(document.head.querySelectorAll('link[rel="stylesheet"][href]'))
                .map((link) => [link.href, link])
        );
        const nextStyles = new Set(
            Array.from(nextDocument.head.querySelectorAll('link[rel="stylesheet"][href]'))
                .map((link) => link.href)
        );

        // Cargar primero las nuevas hojas de estilo y esperar a que estén listas antes de cambiar el DOM
        const pendingLoads = [];
        nextDocument.head.querySelectorAll('link[rel="stylesheet"][href]').forEach((link) => {
            if (!currentStyles.has(link.href)) {
                const clone = link.cloneNode(true);
                pendingLoads.push(waitForStylesheet(clone));
                document.head.appendChild(clone);
            }
        });

        if (pendingLoads.length > 0) {
            await Promise.all(pendingLoads);
        }

        // Retornar función de limpieza para remover estilos viejos solo después del reemplazo del DOM
        return () => {
            oldInlineStyles.forEach((style) => style.remove());
            currentStyles.forEach((link, href) => {
                if (!nextStyles.has(href)) link.remove();
            });
        };
    }

    function ensureLoadedScripts() {
        const scriptKey = (src) => {
            const url = new URL(src, window.location.href);
            return url.origin === window.location.origin ? url.pathname : url.href;
        };
        if (!loadedScripts) {
            loadedScripts = new Set(
                Array.from(document.scripts)
                    .map((script) => script.src)
                    .filter(Boolean)
                    .map(scriptKey)
            );
        }
        return scriptKey;
    }

    function pageScripts(nextDocument) {
        const scriptKey = ensureLoadedScripts();
        return Array.from(new Set(Array.from(nextDocument.scripts)
            .filter((script) => script.src)
            .map((script) => script.src)
            .filter((src) => !loadedScripts.has(scriptKey(src)))));
    }

    function registerInlineScript(src) {
        const url = new URL(src, window.location.href);
        loadedScripts.add(url.origin === window.location.origin ? url.pathname : url.href);
    }

    function runInlineScripts(nextDocument) {
        nextDocument.querySelectorAll('script:not([src])').forEach((source) => {
            if (source.hasAttribute('data-ajax-persistent')) return;
            const type = (source.type || 'text/javascript').toLowerCase();
            if (type !== 'text/javascript' && type !== 'application/javascript' && type !== 'module') return;

            const sourceText = source.textContent || '';
            if (!sourceText.trim()) return;

            const script = document.createElement('script');
            if (source.type) script.type = source.type;
            script.dataset.ajaxInlineScript = 'true';
            script.textContent = sourceText;

            const originalDocumentListener = document.addEventListener;
            const originalWindowListener = window.addEventListener;
            document.addEventListener = function (type, listener, options) {
                if ((type === 'DOMContentLoaded' || type === 'load') && typeof listener === 'function') {
                    return window.AppPageLifecycle.onPageLoad(
                        () => listener.call(document, new Event(type)),
                        { once: true }
                    );
                }
                pageScopedListeners.push([document, type, listener, options]);
                return originalDocumentListener.call(this, type, listener, options);
            };
            window.addEventListener = function (type, listener, options) {
                if ((type === 'DOMContentLoaded' || type === 'load') && typeof listener === 'function') {
                    return window.AppPageLifecycle.onPageLoad(
                        () => listener.call(window, new Event(type)),
                        { once: true }
                    );
                }
                pageScopedListeners.push([window, type, listener, options]);
                return originalWindowListener.call(this, type, listener, options);
            };

            try {
                document.body.appendChild(script);
            } finally {
                document.addEventListener = originalDocumentListener;
                window.addEventListener = originalWindowListener;
            }
        });
    }

    function loadScript(src) {
        return new Promise((resolve, reject) => {
            const script = document.createElement('script');
            script.src = src;
            script.onload = () => {
                registerInlineScript(src);
                resolve();
            };
            script.onerror = () => reject(new Error(`No se pudo cargar el script ${src}`));
            document.body.appendChild(script);
        });
    }

    async function renderResponse(response, requestedUrl, replaceHistory, listState) {
        const html = await response.text();
        const nextDocument = new DOMParser().parseFromString(html, 'text/html');
        const currentContent = document.querySelector(contentSelector);
        const nextContent = nextDocument.querySelector(contentSelector);
        const currentShell = document.body.dataset.ajaxShell;
        const nextShell = nextDocument.body.dataset.ajaxShell;
        const destination = new URL(response.url || requestedUrl.href, window.location.href);
        const sameList = listState && destination.pathname === window.location.pathname
            && destination.origin === window.location.origin
            && destination.search === window.location.search;

        const isRenderableStatus = response.ok || response.status === 400 || response.status === 422;
        if (!isRenderableStatus || !currentContent || !nextContent || !currentShell || currentShell !== nextShell ||
            !canNavigateTo(destination)) {
            window.location.assign(response.url || requestedUrl.href);
            return false;
        }

        document.title = nextDocument.title;
        const cleanupOldStyles = await synchronizeStyles(nextDocument);
        synchronizeNavigationChrome(nextDocument);
        synchronizeMessages(nextDocument);
        pageScopedListeners.forEach(([target, type, listener, options]) => {
            target.removeEventListener(type, listener, options);
        });
        pageScopedListeners = [];
        if (window.jQuery && window.jQuery.fn.dataTable) {
            let dataTablesDestroyed = true;
            window.jQuery(currentContent).find('table').each(function () {
                if (window.jQuery.fn.dataTable.isDataTable(this)) {
                    try {
                        window.jQuery(this).DataTable().destroy();
                    } catch (error) {
                        console.error('No se pudo cerrar una tabla antes de la navegación AJAX.', error);
                        dataTablesDestroyed = false;
                        return false;
                    }
                }
            });
            if (!dataTablesDestroyed) {
                window.location.assign(response.url || requestedUrl.href);
                return false;
            }
        }
        if (typeof window.cleanupOrphanTooltips === 'function') {
            window.cleanupOrphanTooltips();
        } else {
            document.querySelectorAll('.tooltip').forEach((t) => t.remove());
        }
        window.AppPageLifecycle.beginNavigation();
        currentContent.replaceWith(nextContent);
        if (typeof cleanupOldStyles === 'function') cleanupOldStyles();

        if (sameList) {
            nextContent.querySelectorAll(listFilters).forEach((field) => {
                const value = listState.filters.get(field.id || field.name);
                if (value !== undefined) field.value = value;
            });
            nextContent.querySelectorAll('table').forEach((element, index) => {
                const saved = listState.tables.get(tableKey(element, index))?.page;
                if (!saved?.serverSide) return;
                element.dataset.resumeTableStart = saved.start;
                element.dataset.resumeTableLength = saved.length;
            });
        }
        if (lockHistory) {
            lockedUrl = destination.href;
            window.history.replaceState({ appHistoryLock: true }, '', destination);
        } else if (replaceHistory) {
            window.history.replaceState({}, '', destination);
        } else {
            window.history.pushState({}, '', destination);
        }

        try {
            for (const src of pageScripts(nextDocument)) {
                await loadScript(src);
            }
            runInlineScripts(nextDocument);
        } catch (error) {
            AppHTTP.showError('No se pudieron cargar los componentes de esta página.');
            console.error(error);
        } finally {
            window.AppPageLifecycle.finishNavigation();
        }

        if (sameList) restoreListTables(nextContent, listState);
        currentContent.removeAttribute('aria-busy');
        window.scrollTo({ top: sameList ? listState.scrollY : 0, behavior: 'instant' });
        return true;
    }

    async function navigate(url, options = {}) {
        const destination = new URL(url, window.location.href);
        if (!canNavigateTo(destination)) {
            window.location.assign(destination.href);
            return;
        }

        ensureLoadedScripts();
        if (activeRequest) activeRequest.abort();
        activeRequest = new AbortController();
        const requestController = activeRequest;
        const headers = { 'X-App-Navigation': 'true' };
        const listState = (options.method === 'POST' || options.listState)
            ? (options.listState || captureListState()) : null;
        if (options.method === 'POST' && listState) {
            headers['X-App-List-Location'] = window.location.pathname + window.location.search;
        }
        if ((options.method || 'GET').toUpperCase() !== 'GET') {
            clearPrefetchCache();
        }
        const fetchOptions = {
            method: options.method || 'GET',
            headers,
            signal: requestController.signal,
            credentials: 'same-origin'
        };
        if (options.body) fetchOptions.body = options.body;

        setNavigationPending(true);
        let renderingResponse = false;
        try {
            let response = null;
            const cached = fetchOptions.method === 'GET' && !options.bypassPrefetch
                ? getPrefetched(destination.href)
                : null;
            if (cached) {
                prefetchCache.delete(destination.href);
                response = new Response(cached.html, {
                    status: 200,
                    headers: { 'Content-Type': 'text/html; charset=utf-8' }
                });
                Object.defineProperty(response, 'url', { value: cached.finalUrl });
            } else {
                response = await fetch(destination.href, fetchOptions);
            }
            if (requestController !== activeRequest) return;
            if (response.headers.get('content-disposition')?.includes('attachment')) {
                window.location.assign(response.url || destination.href);
                return;
            }
            const contentType = response.headers.get('content-type') || '';

            if (contentType.includes('application/json')) {
                const data = await response.json();
                if (!response.ok || data.status === 'error' || data.error) {
                    throw new Error(data.message || data.error || 'No se pudo completar la solicitud.');
                }
                if (data.message && window.Swal) {
                    Swal.fire({ icon: 'success', text: data.message, toast: true, position: 'top-end', timer: 3000, showConfirmButton: false });
                }
                await navigate(window.location.href, { replaceHistory: true, listState });
                return;
            }

            renderingResponse = true;
            const rendered = await renderResponse(
                response,
                destination,
                options.replaceHistory || fetchOptions.method !== 'GET',
                listState
            );
            renderingResponse = false;
            if (!rendered) return;
        } catch (error) {
            if (error.name !== 'AbortError') {
                console.error(error);
                if (renderingResponse) {
                    window.location.assign(destination.href);
                    return;
                }
                AppHTTP.showError(error.message || 'No se pudo completar la solicitud.');
            }
        } finally {
            if (requestController === activeRequest) {
                activeRequest = null;
                setNavigationPending(false);
            }
        }
    }

    document.addEventListener('pointerover', (event) => {
        const link = event.target?.closest?.('.sidebar a[href], .mobile-bottom-nav a[href], .navbar a[href]');
        if (link) schedulePrefetch(link);
    }, { passive: true });

    document.addEventListener('click', (event) => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        const target = event.target instanceof Element ? event.target : null;
        const link = target?.closest('a[href]');
        if (!link || link.target || link.hasAttribute('download') || link.closest('[data-bs-toggle]') ||
            link.classList.contains('confirm-logout') || link.href.endsWith('#')) return;

        const destination = new URL(link.href, window.location.href);
        if (!canNavigateTo(destination) || destination.pathname === window.location.pathname &&
            destination.search === window.location.search && destination.hash) return;

        event.preventDefault();
        navigate(destination.href);
    });

    document.addEventListener('submit', (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement) || event.defaultPrevented ||
            !form.closest(contentSelector) || form.target || form.dataset.ajax === 'false' ||
            form.enctype === 'multipart/form-data' || hasFileInput(form)) return;

        const destination = new URL(form.action || window.location.href, window.location.href);
        if (!canNavigateTo(destination)) return;

        event.preventDefault();
        const method = (form.method || 'GET').toUpperCase();
        if (method === 'GET') {
            const params = new URLSearchParams(new FormData(form));
            destination.search = params.toString();
            navigate(destination.href);
            return;
        }

        const formData = event.submitter
            ? new FormData(form, event.submitter)
            : new FormData(form);
        navigate(destination.href, { method, body: formData });
    });

    const lockHistory = Boolean(document.body?.dataset?.ajaxShell)
        && document.body.dataset.ajaxShell !== 'landing';
    let lockedUrl = window.location.href;
    if (lockHistory && window.history && typeof window.history.pushState === 'function') {
        window.history.replaceState({ appHistoryLock: true }, '', lockedUrl);
        window.history.pushState({ appHistoryLock: true }, '', lockedUrl);
    }

    window.addEventListener('popstate', () => {
        if (lockHistory) {
            window.history.pushState({ appHistoryLock: true }, '', lockedUrl);
            return;
        }
        navigate(window.location.href, { replaceHistory: true });
    });

    window.addEventListener('pageshow', (event) => {
        if (!lockHistory) return;
        const navEntries = window.performance && typeof window.performance.getEntriesByType === 'function'
            ? window.performance.getEntriesByType('navigation')
            : [];
        const isBackForward = event.persisted
            || (navEntries.length > 0 && navEntries[0].type === 'back_forward');
        if (isBackForward) {
            window.location.replace('/usuarios/panel/');
        }
    });

    return { navigate };
})();
