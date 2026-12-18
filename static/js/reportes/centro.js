function iniciarCentroDeReportes() {
    const centro = document.querySelector("[data-reportes]");
    if (!centro || centro.dataset.reportesInicializado) return;

    const formulario = centro.querySelector("#centro-filtros");
    if (!formulario) return;
    centro.dataset.reportesInicializado = "true";
    const periodo = centro.querySelector("[name=periodo]");
    if (periodo) {
        const fechas = formulario.querySelectorAll("input[type=date]");
        periodo.addEventListener("change", () => {
            if (periodo.value) for (const campo of fechas) campo.value = "";
        });
        for (const campo of fechas) {
            campo.addEventListener("change", () => {
                if (campo.value) periodo.value = "";
            });
        }
    }
    formulario.addEventListener("submit", () => {
        const boton = formulario.querySelector("[type=submit]");
        boton.disabled = true;
        boton.querySelector("span").textContent = "Aplicando…";
    });
    window.addEventListener("pageshow", () => {
        const boton = formulario.querySelector("[type=submit]");
        boton.disabled = false;
        boton.querySelector("span").textContent = "Aplicar filtros";
    });

    function iniciarResultados(contenedor) {
        window.ReportesGraficas?.iniciar(contenedor);

        const tabla = contenedor.querySelector(".centro-tabla");
        const tonos = {
            aprobado: "verde", pagada: "verde", entregado: "verde", activo: "verde", recibida: "verde",
            cancelado: "rojo", cancelada: "rojo", rechazada: "rojo", rechazado: "rojo", anulada: "rojo", vencida: "rojo",
            pendiente: "amarillo", "pago parcial": "amarillo",
        };
        tabla?.querySelectorAll("th").forEach((columna, indice) => {
            const clave = columna.dataset.campo || "";
            const numerico = columna.textContent.includes("COP") ||
                ["cantidad", "actual", "minimo", "unidades", "registros", "pedidos", "materiales"].includes(clave);
            if (numerico) columna.classList.add("centro-numero");
            for (const fila of tabla.tBodies[0].rows) {
                const celda = fila.cells[indice];
                if (!celda || celda.colSpan > 1) continue;
                if (numerico) celda.classList.add("centro-numero");
                if ((clave === "estado" || clave.endsWith("__estado")) && !celda.querySelector(".centro-badge")) {
                    const etiqueta = document.createElement("span");
                    etiqueta.textContent = celda.textContent;
                    etiqueta.className = "centro-badge";
                    const tono = tonos[etiqueta.textContent.trim().toLowerCase()];
                    if (tono) etiqueta.classList.add("tono-" + tono);
                    celda.replaceChildren(etiqueta);
                }
            }
        });

        const estado = contenedor.querySelector("[data-estado]");
        contenedor.querySelectorAll("[data-export]").forEach((enlace) => {
            enlace.addEventListener("click", async (evento) => {
                if (enlace.getAttribute("aria-disabled") === "true") {
                    evento.preventDefault();
                    return;
                }
                if (evento.ctrlKey || evento.metaKey || evento.shiftKey || evento.altKey) return;
                evento.preventDefault();
                enlace.setAttribute("aria-disabled", "true");
                enlace.setAttribute("aria-busy", "true");
                const formato = enlace.textContent.trim();
                estado.hidden = false;
                estado.textContent = "Preparando la descarga de " + formato + "…";
                try {
                    const respuesta = await fetch(enlace.href);
                    if (!respuesta.ok || !respuesta.headers.get("Content-Disposition")?.includes("attachment")) {
                        throw new Error("Exportación no disponible");
                    }
                    const url = URL.createObjectURL(await respuesta.blob());
                    const descarga = document.createElement("a");
                    descarga.href = url;
                    descarga.download = respuesta.headers.get("Content-Disposition").match(/filename="([^"]+)"/)?.[1] || "reporte";
                    document.body.append(descarga);
                    descarga.click();
                    descarga.remove();
                    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
                    estado.textContent = "Descarga de " + formato + " iniciada.";
                } catch {
                    estado.textContent = "No se pudo descargar el " + formato + ". Vuelve a intentarlo.";
                } finally {
                    enlace.removeAttribute("aria-disabled");
                    enlace.removeAttribute("aria-busy");
                }
            });
        });
    }

    let resultadosActuales = centro.querySelector("[data-resultados-reportes]");
    iniciarResultados(centro);
    const aviso = centro.querySelector("[data-busqueda-reporte]");
    let espera;
    let solicitud;

    formulario.addEventListener("input", (evento) => {
        if (!evento.target.matches('input[type="text"][name], input[type="search"][name]')) return;
        clearTimeout(espera);
        solicitud?.abort();
        if (!evento.isComposing) espera = setTimeout(actualizarResultados, 350);
    });
    formulario.addEventListener("compositionend", (evento) => {
        if (!evento.target.matches('input[type="text"][name], input[type="search"][name]')) return;
        clearTimeout(espera);
        espera = setTimeout(actualizarResultados, 350);
    });
    formulario.addEventListener("submit", () => {
        clearTimeout(espera);
        solicitud?.abort();
    });

    async function actualizarResultados() {
        const control = new AbortController();
        solicitud = control;
        const url = new URL(formulario.action, window.location.href);
        url.search = new URLSearchParams(new FormData(formulario));
        aviso.textContent = "Buscando…";
        resultadosActuales.setAttribute("aria-busy", "true");
        try {
            const respuesta = await fetch(url, {
                signal: control.signal,
                headers: {"X-Reportes-Fragmento": "resultados"},
            });
            if (!respuesta.ok) throw new Error("Consulta no disponible");
            const pagina = new DOMParser().parseFromString(await respuesta.text(), "text/html");
            const nuevos = pagina.querySelector("[data-resultados-reportes]");
            const resumen = pagina.querySelector("[data-resumen-reportes]");
            if (!nuevos || !resumen || control.signal.aborted || !centro.isConnected) return;
            const jquery = window.jQuery;
            const anterior = resultadosActuales.querySelector(".centro-tabla");
            const tablaActiva = anterior && jquery?.fn.dataTable?.isDataTable(anterior)
                ? jquery(anterior).DataTable() : null;
            const opciones = tablaActiva ? {...tablaActiva.init(), pageLength: tablaActiva.page.len()} : null;
            tablaActiva?.destroy();
            resultadosActuales.replaceWith(nuevos);
            resultadosActuales = nuevos;
            const resumenAnterior = centro.querySelector("[data-resumen-reportes]");
            if (window.ReportesGraficas) window.ReportesGraficas.actualizarResumen(resumenAnterior, resumen);
            else resumenAnterior.replaceWith(resumen);
            iniciarResultados(nuevos);
            const tablaNueva = nuevos.querySelector(".centro-tabla");
            if (opciones && tablaNueva?.querySelector("tbody tr:not(:has(.centro-vacio))")) {
                jquery(tablaNueva).DataTable(opciones);
            }
            history.replaceState(history.state, "", url);
            aviso.textContent = nuevos.dataset.total === "1"
                ? "1 registro encontrado."
                : nuevos.dataset.total + " registros encontrados.";
        } catch (error) {
            if (!control.signal.aborted) aviso.textContent = "No se pudo actualizar la búsqueda. Revisa los filtros o pulsa Aplicar filtros.";
        } finally {
            if (solicitud === control) resultadosActuales.removeAttribute("aria-busy");
        }
    }
}

if (window.AppPageLifecycle) {
    window.AppPageLifecycle.onPageLoad(iniciarCentroDeReportes);
} else {
    iniciarCentroDeReportes();
}
