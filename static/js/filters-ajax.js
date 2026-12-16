(function (global) {
    function _isManagedByMaterialesAjax(form) {
        if (!form) return false;
        const matTable = document.getElementById('tablaMateriales');
        if (!matTable) return false;
        const container = form.closest('.inventory-materials-container, .inventory-materials-page, main') || document;
        return container.contains(matTable);
    }

    function findTargetTbody(form) {
        if (!form) return null;
        const tbodyId = form.dataset.tbodyId;
        if (tbodyId) {
            const byId = document.getElementById(tbodyId);
            if (byId) return byId;
        }
        const scopes = [
            form.closest('.table-container'),
            form.closest('.inventory-materials-container'),
            form.closest('.tab-pane'),
            form.closest('.container-fluid'),
            form.closest('main'),
            document,
        ];
        for (let i = 0; i < scopes.length; i++) {
            const scope = scopes[i];
            if (!scope) continue;
            const tables = scope.querySelectorAll('table');
            for (let j = 0; j < tables.length; j++) {
                const t = tables[j];
                if (t.id === 'tablaMateriales') continue;
                const tb = t.querySelector('tbody');
                if (tb) return tb;
            }
        }
        return null;
    }

    function isAjaxRequest(form) {
        if (!form || form.dataset.noAjaxFilter === 'true') return false;
        if (_isManagedByMaterialesAjax(form)) return false;
        if (form.matches('[data-filter-panel]') || form.closest('[data-filter-panel]')) return false;
        if (form.dataset.ajaxFilterForm === 'true' || Boolean(form.dataset.tbodyId)) return true;
        if ((form.method || 'get').toLowerCase() !== 'get' || form.dataset.ajax === 'false') return false;
        return Boolean(form.closest('.filter-bar-card, .filter-card-container') && findTargetTbody(form));
    }

    function _extractAndSyncPagination(html, fallbackTbodyId) {
        if (!html || !html.includes('data-ajax-pagination-sync')) {
            return html;
        }
        const regex = /<template\s+data-ajax-pagination-sync="([^"]+)"[^>]*>([\s\S]*?)<\/template>/gi;
        const cleaned = html.replace(regex, function (_match, targetId, innerHtml) {
            const id = targetId || fallbackTbodyId;
            if (id) {
                const container = document.querySelector('[data-ajax-pagination-for="' + id + '"]');
                if (container) {
                    const tmp = document.createElement('div');
                    tmp.innerHTML = innerHtml.trim();
                    const replacement = tmp.firstElementChild;
                    if (replacement) {
                        container.replaceWith(replacement);
                    }
                }
            }
            return '';
        });
        return cleaned;
    }

    function _replaceTbodySafe(tbody, newInnerHtml) {
        const cleanRowsHtml = _extractAndSyncPagination(newInnerHtml, tbody ? tbody.id : '');
        const tableEl = tbody ? tbody.closest('table') : null;
        const hasDT = Boolean(
            tableEl &&
            global.$ &&
            global.$.fn &&
            global.$.fn.dataTable &&
            global.$.fn.dataTable.isDataTable(tableEl)
        );
        let savedPageLength = 10;
        if (hasDT) {
            try {
                const dt = global.$(tableEl).DataTable();
                savedPageLength = dt.page.len() || 10;
                dt.destroy();
            } catch (_) {}
        }

        tbody.innerHTML = cleanRowsHtml;

        if (hasDT && tableEl && !tableEl.classList.contains('no-datatable')) {
            try {
                global.$(tableEl).DataTable({
                    language: {
                        search: 'Buscar:',
                        lengthMenu: 'Mostrar _MENU_ registros por página',
                        zeroRecords: 'No se encontraron resultados',
                        info: 'Mostrando registros del _START_ al _END_ de un total de _TOTAL_ registros',
                        infoEmpty: 'No hay registros disponibles',
                        infoFiltered: '(filtrado de _MAX_ registros totales)',
                        paginate: {
                            first: 'Primero',
                            last: 'Último',
                            next: 'Siguiente',
                            previous: 'Anterior',
                        },
                    },
                    pageLength: savedPageLength,
                    responsive: true,
                    dom: '<"d-flex justify-content-between align-items-center flex-wrap gap-3 mb-3"l>rt<"d-flex justify-content-between align-items-center flex-wrap gap-3 mt-4"ip>',
                });
            } catch (_) {}
        }
    }

    function saveFocus() {
        const activeEl = document.activeElement;
        return {
            el: activeEl || null,
            id: activeEl ? activeEl.id : null,
            name: activeEl ? activeEl.name : null,
            className: activeEl && activeEl.className && typeof activeEl.className === 'string' ? activeEl.className : null,
            tagName: activeEl ? activeEl.tagName : null,
            formRef: activeEl && activeEl.form ? activeEl.form : null,
            start: activeEl && activeEl.selectionStart !== undefined ? activeEl.selectionStart : null,
            end: activeEl && activeEl.selectionEnd !== undefined ? activeEl.selectionEnd : null,
            value: activeEl && activeEl.value !== undefined ? activeEl.value : null,
        };
    }

    function restoreFocus(saved, scopeForm) {
        if (!saved) return;
        let target = null;
        if (saved.id) target = document.getElementById(saved.id);
        if (!target && saved.name && scopeForm) {
            target = scopeForm.querySelector('[name="' + saved.name + '"]');
        }
        if (!target && saved.name && saved.formRef) {
            try {
                const candidates = saved.formRef.querySelectorAll('[name="' + saved.name + '"]');
                if (candidates && candidates.length) {
                    for (let i = 0; i < candidates.length; i++) {
                        const c = candidates[i];
                        if (!saved.tagName || c.tagName === saved.tagName) {
                            target = c;
                            break;
                        }
                    }
                }
            } catch (_) {}
        }
        if (!target && saved.el && document.body.contains(saved.el)) {
            target = saved.el;
        }
        if (!target && saved.name) {
            const allByName = document.querySelectorAll('[name="' + saved.name + '"]');
            if (allByName && allByName.length) {
                for (let j = 0; j < allByName.length; j++) {
                    const c2 = allByName[j];
                    if (saved.tagName && c2.tagName !== saved.tagName) continue;
                    if (saved.value !== null && typeof c2.value !== 'undefined' && c2.value === saved.value) {
                        target = c2;
                        break;
                    }
                    if (!target) target = c2;
                }
            }
        }
        if (target && typeof target.focus === 'function') {
            try { target.focus({ preventScroll: true }); }
            catch (_) { try { target.focus(); } catch (__) {} }
            if (saved.start !== null && saved.end !== null && typeof target.setSelectionRange === 'function') {
                try { target.setSelectionRange(saved.start, saved.end); } catch (_) {}
            }
        }
    }

    function withFocusPreservation(fn, scopeForm) {
        const saved = saveFocus();
        let result;
        try {
            result = (typeof fn === 'function') ? fn() : fn;
        } finally {
            if (result && typeof result.then === 'function') {
                result.then(function () { restoreFocus(saved, scopeForm); })
                      .catch(function () { restoreFocus(saved, scopeForm); });
            } else {
                restoreFocus(saved, scopeForm);
            }
        }
        return result;
    }

    function debounce(fn, ms) {
        let t = null;
        return function () {
            const ctx = this, args = arguments;
            if (t) clearTimeout(t);
            t = setTimeout(function () { fn.apply(ctx, args); t = null; }, ms);
        };
    }

    global.FocusPreserver = {
        save: saveFocus,
        restore: restoreFocus,
        wrap: withFocusPreservation,
        debounce: debounce,
    };

    function bindStandardAutoFilter(form) {
        if (!form || form.dataset.autoBindDone === '1') return;
        if (!isAjaxRequest(form)) return;
        form.dataset.autoBindDone = '1';

        const tbody = findTargetTbody(form);
        if (!tbody) return;
        const DEBOUNCE_MS = 320;
        let currentQueryString = window.location.search || '';
        let abortController = null;
        let debounceTimer = null;
        let isSyncingFields = false;
        const fields = Array.from(form.elements).filter(field =>
            field.name && field.matches(FILTER_CONTROLS)
        );

        function cancelPendingFilter() {
            if (debounceTimer) {
                clearTimeout(debounceTimer);
                debounceTimer = null;
            }
        }

        function buildUrl() {
            const formData = new FormData(form);
            const params = new URLSearchParams();
            let hasAny = false;
            for (const [k, v] of formData.entries()) {
                if (v !== '' && v !== null && v !== undefined) {
                    params.append(k, v);
                    hasAny = true;
                }
            }
            const baseUrl = form.getAttribute('action') || window.location.pathname;
            const qs = hasAny ? '?' + params.toString() : '';
            return { full: baseUrl + qs, qs: qs, base: baseUrl };
        }

        function reinjectTooltips() {
            if (typeof global.initAppTooltips === 'function') {
                global.initAppTooltips();
            } else if (global.bootstrap && typeof global.bootstrap.Tooltip !== 'undefined') {
                document.querySelectorAll('[data-tooltip], [data-bs-toggle="tooltip"]').forEach((el) => {
                    try { new global.bootstrap.Tooltip(el); } catch (_) {}
                });
            }
        }

        async function applyAjaxFilter(updateHistory = true, force = false) {
            cancelPendingFilter();
            const { full, qs } = buildUrl();
            if (!force && updateHistory && qs === currentQueryString) {
                abortController?.abort();
                return;
            }

            const savedFocus = saveFocus();

            if (abortController) abortController.abort();
            const request = new AbortController();
            abortController = request;

            if (tbody) {
                tbody.style.opacity = '0.45';
                tbody.style.transition = 'opacity 120ms ease';
            }

            try {
                const res = await fetch(full, {
                    method: 'GET',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                    signal: request.signal,
                });
                if (!res.ok) throw new Error('Status ' + res.status);
                const html = await res.text();
                if (request.signal.aborted) return;
                if (tbody) {
                    if (typeof global.cleanupOrphanTooltips === 'function') {
                        global.cleanupOrphanTooltips();
                    } else {
                        document.querySelectorAll('.tooltip').forEach((t) => t.remove());
                    }
                    if (html.includes('<!DOCTYPE') || html.includes('<html')) {
                        try {
                            const parser = new DOMParser();
                            const doc = parser.parseFromString(html, 'text/html');
                            const matchedTbody = (tbody.id ? doc.getElementById(tbody.id) : null) || doc.querySelector('tbody');
                            if (matchedTbody) {
                                _replaceTbodySafe(tbody, matchedTbody.innerHTML);
                                // Actualizar paginación si existe
                                if (tbody.id) {
                                    const curAjaxPag = document.querySelector('[data-ajax-pagination-for="' + tbody.id + '"]');
                                    const newAjaxPag = doc.querySelector('[data-ajax-pagination-for="' + tbody.id + '"]');
                                    if (curAjaxPag && newAjaxPag) {
                                        curAjaxPag.replaceWith(newAjaxPag);
                                    } else if (curAjaxPag && !newAjaxPag) {
                                        curAjaxPag.innerHTML = '';
                                    }
                                }
                                const curPag = document.querySelector('nav[aria-label="Paginación"]');
                                const newPag = doc.querySelector('nav[aria-label="Paginación"]');
                                if (curPag && newPag) {
                                    curPag.innerHTML = newPag.innerHTML;
                                } else if (curPag && !newPag) {
                                    curPag.innerHTML = '';
                                }
                            } else {
                                window.location.href = full;
                                return;
                            }
                        } catch (_) {
                            _replaceTbodySafe(tbody, html);
                        }
                    } else {
                        _replaceTbodySafe(tbody, html);
                    }
                }
                currentQueryString = qs;
                if (updateHistory && qs !== window.location.search) {
                    history.pushState(null, '', full);
                }
                reinjectTooltips();
                if (typeof form.dataset.onAfterUpdate === 'string' && form.dataset.onAfterUpdate && global[form.dataset.onAfterUpdate]) {
                    try { global[form.dataset.onAfterUpdate](html); } catch (_) {}
                }
            } catch (err) {
                if (err.name === 'AbortError') return;
                console.warn('Error en filtro AJAX:', err);
                if (tbody) {
                    window.location.href = buildUrl().full;
                    return;
                }
            } finally {
                if (abortController === request) {
                    abortController = null;
                    tbody.style.opacity = '';
                    restoreFocus(savedFocus, form);
                }
            }
        }

        function scheduleAutoFilter(immediate = false) {
            if (isSyncingFields) return;
            cancelPendingFilter();
            if (immediate) {
                applyAjaxFilter();
                return;
            }
            debounceTimer = setTimeout(function () {
                debounceTimer = null;
                applyAjaxFilter();
            }, DEBOUNCE_MS);
        }

        fields.forEach(field => {
            if (field.tagName === 'SELECT' || field.type === 'date' || field.type === 'month') {
                field.addEventListener('change', function () {
                    scheduleAutoFilter(true);
                });
            } else {
                field.addEventListener('input', function () {
                    scheduleAutoFilter(false);
                });
                field.addEventListener('search', function () {
                    scheduleAutoFilter(true);
                });
            }
        });

        form.addEventListener('keydown', function (event) {
            if (event.key !== 'Enter') return;
            if (event.target.closest('.app-select-panel')) return;
            if (event.target.matches(FILTER_CONTROLS)) {
                event.preventDefault();
                applyAjaxFilter(true, true);
            }
        });

        form.addEventListener('submit', function (event) {
            event.preventDefault();
            applyAjaxFilter(true, true);
        });

        const clearLink = form.querySelector('.filter-clear-btn, .ct-clear-btn');
        clearLink?.addEventListener('click', function (event) {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            isSyncingFields = true;
            resetFilterFields(fields);
            isSyncingFields = false;
            applyAjaxFilter();
        });

        global.addEventListener('popstate', function () {
            if (!form.isConnected) return;
            const params = new URLSearchParams(window.location.search);
            isSyncingFields = true;
            fields.forEach(field => {
                field.value = params.get(field.name) || '';
                field.dispatchEvent(new Event('change'));
            });
            isSyncingFields = false;
            applyAjaxFilter(false);
        });
    }

    /* =====================================================================
       Mejora visual automática para todas las barras de filtro (.filter-bar-card)
       - Agrega íconos dentro de cada campo sin duplicar sus placeholders
       - Decora el filtro desplegable de estado con un indicador semántico
       - Mejora el botón "Limpiar filtros" y soporta limpieza instantánea por AJAX
       ===================================================================== */
    function _inferFieldMeta(el) {
        const name = (el.getAttribute('name') || el.id || '').toLowerCase();
        const tag = el.tagName;
        const type = (el.getAttribute('type') || '').toLowerCase();

        let icon = 'bi-search';
        if (type === 'date') icon = 'bi-calendar3';
        else if (name.includes('estado')) icon = 'bi-sliders2';
        else if (name.includes('vehiculo') || name.includes('placa') || name.includes('tipo_vehiculo')) icon = 'bi-truck';
        else if (name.includes('cliente') || name.includes('usuario') || name.includes('conductor')) icon = 'bi-person';
        else if (name.includes('rol')) icon = 'bi-shield-check';
        else if (name.includes('categoria') || name.includes('tipo') || name.includes('marca')) icon = 'bi-tags';
        else if (name.includes('proveedor')) icon = 'bi-building';
        else if (name.includes('direccion') || name.includes('destino')) icon = 'bi-geo-alt';
        else if (tag === 'SELECT') icon = 'bi-funnel';

        return { icon: icon };
    }

    function _inferDotClass(value, text) {
        const s = ((value || '') + ' ' + (text || '')).toLowerCase();
        if (!value) return '';
        if (/(inactivo|inactiva|cancelado|rechazado|suspendido|bloqueado|salida|bajo|agotado|incidente|fallid|vencid|indisponible|no disponible)/.test(s)) {
            return 'ct-dot--red';
        }
        if (/(disponible|activo|activa|entregado|completado|aprobado|pagado|entrada|resuelt|cerrad|autorizado|verificado)/.test(s)) {
            return 'ct-dot--green';
        }
        if (/(ruta|camino|proceso|asignado|en_transito|transito|admin|conductor)/.test(s)) {
            return 'ct-dot--blue';
        }
        if (/(mantenimiento|pendiente|revision|revisión|correccion|corrección|abiert|espera|cliente|parcial)/.test(s)) {
            return 'ct-dot--amber';
        }
        return 'ct-dot--slate';
    }

    function _updateClearBtnState(form, clearBtn) {
        if (!form || !clearBtn) return;
        const inputs = form.querySelectorAll('input:not([type="hidden"], [type="submit"], .app-select input), select');
        let hasActive = false;
        inputs.forEach(function (el) {
            if ((el.value || '').trim() !== '') hasActive = true;
        });
        clearBtn.classList.toggle('has-active-filters', hasActive);
    }

    /* =====================================================================
       Validación de caracteres por tipo de campo en filtros
       - digits  : solo números (N.° pedido, ID, documento, teléfono)
       - nit     : números y guion (NIT)
       - letters : solo letras y espacios (nombres, clientes, ciudades, conductores)
       - alnum   : letras, números y guion (placas, códigos, licencias)
       - address : letras, números y signos de dirección (# . , - /)
       ===================================================================== */
    const _FILTER_REGEX = {
        digits: /[^0-9]/g,
        nit: /[^0-9-]/g,
        letters: /[^a-zA-ZáéíóúÁÉÍÓÚñÑüÜ\s]/g,
        alnum: /[^a-zA-Z0-9\s-]/g,
        placa_id: /[^a-zA-Z0-9#\s-]/g,
        address: /[^a-zA-ZáéíóúÁÉÍÓÚñÑüÜ0-9\s#.,°/-]/g,
    };

    function _inferInputRule(el) {
        if (!el || el.tagName !== 'INPUT') return null;
        const type = (el.getAttribute('type') || 'text').toLowerCase();
        if (type !== 'text' && type !== 'search') return null;

        const explicit = (el.dataset.filterRule || '').trim().toLowerCase();
        if (explicit && _FILTER_REGEX[explicit]) return explicit;

        const name = (el.getAttribute('name') || el.id || '').toLowerCase();
        const ph = (el.getAttribute('placeholder') || '').toLowerCase();

        // 1. Solo números
        if (
            name === 'id' ||
            name === 'id_pedido' ||
            name === 'id_vehiculo' ||
            name === 'documento' ||
            name === 'telefono' ||
            ph.startsWith('n.° pedido') ||
            ph.startsWith('id ') ||
            ph === 'id' ||
            ph === 'documento' ||
            ph === 'teléfono'
        ) {
            return 'digits';
        }
        if (name === 'nit' || ph === 'nit') {
            return 'nit';
        }

        // 2. Solo letras y espacios (nombres, clientes, ciudades, conductores, tipo texto)
        if (
            name === 'cliente' ||
            name === 'ciudad' ||
            name === 'nombre' ||
            name === 'conductor' ||
            name === 'tipo' ||
            name === 'categoria' ||
            ph.includes('ciudad') ||
            ph.startsWith('cliente') ||
            ph.startsWith('nombre') ||
            ph.startsWith('conductor') ||
            ph.startsWith('tipo de vehículo')
        ) {
            return 'letters';
        }

        // 3. Placas, códigos, licencias (alfanumérico)
        if (
            name === 'vehiculo' ||
            name === 'licencia' ||
            name === 'codigo' ||
            (name === 'placa' && !ph.includes('conductor')) ||
            ph.startsWith('placa') ||
            ph.startsWith('licencia') ||
            ph.startsWith('código')
        ) {
            return 'alnum';
        }

        // 4. Direcciones / destinos / ubicaciones
        if (
            name === 'destino' ||
            name === 'direccion' ||
            name === 'ubicacion' ||
            ph.startsWith('dirección') ||
            ph.startsWith('destino') ||
            ph.startsWith('ubicación')
        ) {
            return 'address';
        }

        return null;
    }

    function _attachInputSanitizer(el) {
        if (!el || el.dataset.ctSanitizerBound === '1') return;
        const rule = _inferInputRule(el);
        if (!rule) return;

        el.dataset.ctSanitizerBound = '1';
        el.dataset.filterRule = rule;
        if (rule === 'digits' || rule === 'nit') {
            el.setAttribute('inputmode', 'numeric');
        }

        const regex = _FILTER_REGEX[rule];
        el.addEventListener('input', function () {
            const raw = el.value;
            const cleaned = raw.replace(regex, '');
            if (cleaned !== raw) {
                const pos = el.selectionStart;
                const diff = raw.length - cleaned.length;
                el.value = cleaned;
                if (pos !== null && typeof el.setSelectionRange === 'function') {
                    const nextPos = Math.max(0, pos - diff);
                    try { el.setSelectionRange(nextPos, nextPos); } catch (_) {}
                }
            }
        }, true);
    }

    const FILTER_CONTROLS = 'input:not([type]), input[type="text"], input[type="search"], input[type="date"], input[type="month"], input[type="number"], select';
    const FILTER_CARDS = '.filter-bar-card, .filter-card-container, [data-filter-panel]';
    const FIELD_LABELS = {
        q: 'Búsqueda', id_pedido: 'Código de pedido', email: 'Correo electrónico',
        estado: 'Estado', rol: 'Rol', metodo: 'Método de pago', stock: 'Stock',
        precio_min: 'Precio mínimo', precio_max: 'Precio máximo', categoria: 'Categoría', fecha: 'Fecha',
        fecha_inicio: 'Desde', fecha_fin: 'Hasta', desde: 'Desde', hasta: 'Hasta',
        tipo: 'Tipo', anio: 'Año', mes: 'Mes', modulo: 'Módulo', accion: 'Acción',
    };
    let nextFilterId = 0;

    function resetFilterFields(fields) {
        fields.forEach(field => {
            field.value = '';
            field.dispatchEvent(new Event('change'));
        });
    }

    function createFilterField(field) {
        const label = field.labels?.[0] || field.parentElement.querySelector('label');
        const priceLabel = ['precio_min', 'precio_max'].includes(field.name) && FIELD_LABELS[field.name];
        const key = field.name || field.id.replace(/^filter-/, '').split('-')[0];
        field.classList.add(field.matches('select') ? 'form-select' : 'form-control');
        const labelText = priceLabel || field.dataset.filterLabel || label?.textContent.trim() ||
            FIELD_LABELS[key] || field.placeholder ||
            field.getAttribute('aria-label') || field.options?.[0]?.textContent.trim() || field.name || 'Búsqueda';
        if (!field.id) field.id = 'ct-filter-' + ++nextFilterId;
        const item = document.createElement('div');
        item.className = 'ct-filter-field';
        const caption = document.createElement('label');
        caption.className = 'ct-filter-caption';
        caption.htmlFor = field.id;
        caption.textContent = labelText.replace(/\.{2,}$|…$/, '');
        item.appendChild(caption);

        const wrap = document.createElement('div');
        wrap.className = 'ct-field-box';
        const icon = document.createElement('i');
        icon.className = 'bi ' + _inferFieldMeta(field).icon + ' ct-field-icon';
        icon.setAttribute('aria-hidden', 'true');
        wrap.append(icon, field);
        item.appendChild(wrap);
        return item;
    }

    function formatAction(button, label, icon) {
        button.classList.add('btn', 'ct-filter-button');
        button.setAttribute('aria-label', label);
        button.setAttribute('title', label);
        button.setAttribute('data-tooltip', label);
        const glyph = document.createElement('i');
        glyph.className = 'bi ' + icon;
        glyph.setAttribute('aria-hidden', 'true');
        const caption = document.createElement('span');
        caption.textContent = label === 'Aplicar filtros' ? 'Aplicar' : label === 'Limpiar filtros' ? 'Limpiar' : label;
        button.replaceChildren(glyph, caption);
    }

    function enhanceFilterBar(card) {
        if (card.dataset.ctFilterEnhanced === '1') return;
        const form = card.matches('form') ? card : card.querySelector('form') || card;
        const controls = Array.from(form.querySelectorAll(FILTER_CONTROLS)).filter(field =>
            !field.closest('.app-select, .d-none, [hidden]:not(select[data-app-select])')
        );
        if (!controls.length) return;

        const isForm = form.matches('form');
        const oldChildren = Array.from(form.children).filter(child => !child.matches('input[type="hidden"]'));
        const grid = document.createElement('div');
        grid.className = 'ct-filter-grid';
        let applyBtn = form.querySelector('button[type="submit"], button[data-filter-apply]');
        if (!applyBtn) {
            applyBtn = document.createElement('button');
            applyBtn.type = isForm ? 'submit' : 'button';
        } else if (isForm) {
            applyBtn.type = 'submit';
        }

        let clearBtn = form.querySelector(
            '.filter-clear-btn, .ct-clear-btn, [id^="clear-filters"], [id^="btn-limpiar"], [title^="Limpiar"]'
        );
        if (!clearBtn) {
            clearBtn = document.createElement(isForm ? 'a' : 'button');
            if (isForm) clearBtn.href = form.getAttribute('action') || window.location.pathname;
            else clearBtn.type = 'button';
        }

        card.dataset.ctFilterEnhanced = '1';
        card.classList.add('ct-filter-enhanced');
        form.classList.add('ct-filter-form');
        // Mantener juntos los extremos de cada rango cuando cambia el ancho del panel.
        const ranges = [
            ['precio_min', 'precio_max'], ['fecha_inicio', 'fecha_fin'],
            ['desde', 'hasta'], ['fecha_desde', 'fecha_hasta'],
        ];
        let pair;
        controls.forEach(function (el, index) {
            const field = createFilterField(el);
            const wrap = field.querySelector('.ct-field-box');
            if (pair) {
                pair.appendChild(field);
                pair = null;
            } else if (ranges.some(([start, end]) => el.name === start && controls[index + 1]?.name === end)) {
                pair = document.createElement('div');
                pair.className = 'ct-filter-pair';
                pair.appendChild(field);
                grid.appendChild(pair);
            } else {
                grid.appendChild(field);
            }

            if (el.tagName === 'SELECT' && (el.name || el.id || '').toLowerCase().includes('estado')) {
                const statusDot = document.createElement('span');
                statusDot.className = 'ct-status-dot';
                statusDot.setAttribute('aria-hidden', 'true');
                wrap.appendChild(statusDot);
                el.classList.add('ct-status-select');

                const syncStatusStyle = function () {
                    Array.from(el.options).forEach(function (option) {
                        const optionTone = _inferDotClass(option.value, option.textContent).replace('ct-dot--', '');
                        if (optionTone) option.dataset.ctStatusTone = optionTone;
                    });

                    const selected = el.options[el.selectedIndex];
                    const toneClass = selected ? _inferDotClass(selected.value, selected.textContent) : '';
                    const tone = toneClass.replace('ct-dot--', '');
                    statusDot.className = 'ct-status-dot' + (tone ? ' ct-status-dot--' + tone : '');
                    el.classList.remove('ct-status-select--green', 'ct-status-select--blue', 'ct-status-select--amber', 'ct-status-select--red', 'ct-status-select--slate');
                    if (tone) el.classList.add('ct-status-select--' + tone);
                };

                el.addEventListener('change', syncStatusStyle);
                syncStatusStyle();
            }
            if (card.matches('.filter-bar-card, .filter-card-container') && !card.matches('form')) {
                _attachInputSanitizer(el);
            }
        });

        const actions = document.createElement('div');
        actions.className = 'ct-filter-actions';
        clearBtn.classList.add('filter-clear-btn', 'ct-clear-btn');
        formatAction(clearBtn, 'Limpiar filtros', 'bi-eraser');
        formatAction(applyBtn, card.dataset.filterApplyLabel || 'Aplicar filtros', 'bi-funnel');
        applyBtn.classList.add('ct-filter-button--apply');
        actions.append(clearBtn, applyBtn);
        oldChildren.forEach(child => {
            if (child.parentElement === form) child.remove();
        });
        form.append(grid, actions);

        const syncClear = () => _updateClearBtnState(form, clearBtn);
        controls.forEach(field => {
            field.addEventListener('input', syncClear);
            field.addEventListener('change', syncClear);
        });
        syncClear();

        if (!isForm) {
            const container = card.closest('.tab-pane') || document;
            const table = card.dataset.filterTable
                ? document.getElementById(card.dataset.filterTable)
                : container.querySelector('table');
            const searchable = controls.filter(field => field.dataset.filterColumn !== undefined);
            const apply = () => {
                if (!table || !global.$?.fn?.dataTable?.isDataTable(table)) return;
                const dataTable = global.$(table).DataTable();
                searchable.forEach(field => {
                    dataTable.column(Number(field.dataset.filterColumn)).search(field.value);
                });
                dataTable.draw();
            };
            const debouncedApply = debounce(apply, 220);
            let isResetting = false;
            searchable.forEach(field => {
                if (field.tagName === 'SELECT' || field.type === 'date' || field.type === 'month') {
                    field.addEventListener('change', () => {
                        if (!isResetting) apply();
                    });
                } else {
                    field.addEventListener('input', () => {
                        if (!isResetting) debouncedApply();
                    });
                    field.addEventListener('search', () => {
                        if (!isResetting) apply();
                    });
                }
            });
            applyBtn.addEventListener('click', apply);
            clearBtn.addEventListener('click', () => {
                isResetting = true;
                resetFilterFields(controls);
                isResetting = false;
                apply();
            });
            form.addEventListener('keydown', event => {
                if (event.key !== 'Enter') return;
                if (event.target.closest('.app-select-panel')) return;
                if (event.target.matches(FILTER_CONTROLS)) {
                    event.preventDefault();
                    apply();
                }
            });
        } else {
            form.addEventListener('keydown', event => {
                if (event.key !== 'Enter') return;
                if (event.target.closest('.app-select-panel')) return;
                if (event.target.matches('select')) {
                    event.preventDefault();
                    if (typeof form.requestSubmit === 'function') form.requestSubmit();
                    else form.submit();
                }
            });
        }
    }

    function initAll(scope) {
        const root = scope || document;
        root.querySelectorAll('.ct-quick-filters').forEach(strip => strip.remove());
        root.querySelectorAll(FILTER_CARDS).forEach(card => {
            if (!card.parentElement.closest(FILTER_CARDS)) enhanceFilterBar(card);
        });
        root.querySelectorAll(
            'form[data-ajax-filter-form="true"], form[data-tbody-id], .filter-bar-card form, .filter-card-container form, form.filter-bar-card, form.filter-card-container'
        ).forEach(bindStandardAutoFilter);
    }

    let _activePageFetch = null;

    document.addEventListener('click', async function (event) {
        const btn = event.target.closest('.ct-ajax-page-link[data-page]');
        if (!btn || btn.disabled || btn.classList.contains('is-active') || btn.classList.contains('is-disabled')) {
            return;
        }
        const pagContainer = btn.closest('[data-ajax-pagination-for]');
        if (!pagContainer) return;

        const tbodyId = pagContainer.dataset.ajaxPaginationFor;
        const pageParam = pagContainer.dataset.pageParam || 'page';
        const targetPage = btn.dataset.page;
        const tbody = tbodyId ? document.getElementById(tbodyId) : null;
        if (!tbody || !targetPage) return;

        event.preventDefault();

        const baseUrl = pagContainer.dataset.ajaxUrl || window.location.pathname;
        const params = new URLSearchParams(window.location.search);

        // Sincronizar con el formulario de filtro si existe en la página
        const filterForm = document.querySelector('form[data-tbody-id="' + tbodyId + '"]')
            || document.querySelector('form[data-ajax-filter-form="true"]');
        if (filterForm) {
            const fd = new FormData(filterForm);
            for (const [k, v] of fd.entries()) {
                if (v !== '' && v !== null && v !== undefined) {
                    params.set(k, v);
                } else {
                    params.delete(k);
                }
            }
        }
        params.set(pageParam, targetPage);
        if (pagContainer.dataset.ajaxTab) {
            params.set('tab', pagContainer.dataset.ajaxTab);
        }
        const targetUrl = baseUrl + '?' + params.toString();

        if (_activePageFetch) _activePageFetch.abort();
        const controller = new AbortController();
        _activePageFetch = controller;

        tbody.style.opacity = '0.45';
        tbody.style.transition = 'opacity 120ms ease';

        try {
            const res = await fetch(targetUrl, {
                method: 'GET',
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
                credentials: 'same-origin',
                signal: controller.signal,
            });
            if (!res.ok) throw new Error('Status ' + res.status);
            const html = await res.text();
            if (controller.signal.aborted) return;

            if (typeof global.cleanupOrphanTooltips === 'function') {
                global.cleanupOrphanTooltips();
            }
            if (html.includes('<!DOCTYPE') || html.includes('<html')) {
                const parser = new DOMParser();
                const doc = parser.parseFromString(html, 'text/html');
                const matchedTbody = doc.getElementById(tbodyId);
                const matchedPag = doc.querySelector('[data-ajax-pagination-for="' + tbodyId + '"]');
                if (matchedTbody) {
                    _replaceTbodySafe(tbody, matchedTbody.innerHTML);
                    if (matchedPag) {
                        const curPag = document.querySelector('[data-ajax-pagination-for="' + tbodyId + '"]');
                        if (curPag) curPag.replaceWith(matchedPag);
                    }
                } else {
                    window.location.href = targetUrl;
                    return;
                }
            } else {
                _replaceTbodySafe(tbody, html);
            }
            history.replaceState(null, '', targetUrl);
            if (typeof global.initAppTooltips === 'function') {
                global.initAppTooltips();
            }
            const tableTop = tbody.closest('.table-container, .table-responsive, table');
            if (tableTop && typeof tableTop.scrollIntoView === 'function') {
                const rect = tableTop.getBoundingClientRect();
                if (rect.top < 0) {
                    tableTop.scrollIntoView({ behavior: 'smooth', block: 'start' });
                }
            }
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            window.location.href = targetUrl;
        } finally {
            if (_activePageFetch === controller) _activePageFetch = null;
            tbody.style.opacity = '1';
        }
    });

    if (global.AppPageLifecycle && typeof global.AppPageLifecycle.onPageLoad === 'function') {
        global.AppPageLifecycle.onPageLoad(function () { initAll(); });
    } else {
        document.addEventListener('DOMContentLoaded', function () { initAll(); });
    }

    global.AjaxFilters = { init: initAll, bind: bindStandardAutoFilter, enhance: enhanceFilterBar };
})(window);
