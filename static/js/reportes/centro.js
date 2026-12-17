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
        const pastel = contenedor.querySelector(".centro-pastel");
        if (pastel) {
            const escena = pastel.closest(".centro-pastel-escena");
            const detalle = contenedor.querySelector("[data-pastel-detalle]");
            const ayuda = detalle.textContent;
            const colores = ["#e3a126", "#3867ae", "#32a8cc", "#168461", "#c74355", "#78879c"];
            const estados = [...contenedor.querySelectorAll(".centro-pastel-leyenda li")];
            const total = estados.reduce((suma, estado) => suma + Number(estado.dataset.cantidad), 0);
            const segmentos = [];
            const giro = 35;
            let acumulado = 0;
            let fijo = null;
            let resaltado = null;

            function mostrar(segmento) {
                const activo = segmento ?? fijo;
                resaltado?.pieza.classList.remove("pastel-activo");
                resaltado?.estado.classList.remove("pastel-activo");
                activo?.pieza.classList.add("pastel-activo");
                activo?.estado.classList.add("pastel-activo");
                resaltado = activo;
                detalle.textContent = activo ? activo.estado.title : ayuda;
            }

            function seleccionar(segmento) {
                fijo = fijo === segmento ? null : segmento;
                for (const item of segmentos) item.boton.setAttribute("aria-pressed", String(item === fijo));
                mostrar(null);
            }

            estados.forEach((estado, indice) => {
                const color = colores[indice % colores.length];
                const cantidad = Number(estado.dataset.cantidad);
                estado.style.setProperty("--cr-segmento", color);
                if (!cantidad || !total) return;
                const inicio = acumulado / total;
                acumulado += cantidad;
                const fin = acumulado / total;
                const angulo = ((inicio + fin) * 180 + giro) * Math.PI / 180;
                const pieza = document.createElement("span");
                pieza.className = "centro-pastel-pieza";
                pieza.style.setProperty("--cr-segmento", color);
                pieza.style.setProperty("--cr-mascara", `conic-gradient(from ${giro}deg, transparent 0turn ${inicio}turn, #000 ${inicio}turn ${fin}turn, transparent ${fin}turn 1turn)`);
                pieza.style.setProperty("--cr-x", `${Math.sin(angulo) * 13}px`);
                pieza.style.setProperty("--cr-y", `${-Math.cos(angulo) * 13 - 6}px`);
                pastel.append(pieza);
                const boton = document.createElement("button");
                boton.type = "button";
                boton.setAttribute("aria-pressed", "false");
                boton.append(...estado.childNodes);
                estado.append(boton);
                const item = {inicio, fin, pieza, estado, boton};
                segmentos.push(item);
                boton.addEventListener("pointerenter", () => mostrar(item));
                boton.addEventListener("pointerleave", () => mostrar(null));
                boton.addEventListener("focus", () => mostrar(item));
                boton.addEventListener("blur", () => mostrar(null));
                boton.addEventListener("click", () => seleccionar(item));
            });

            function segmentoEn(evento) {
                const caja = pastel.getBoundingClientRect();
                const x = 2 * (evento.clientX - caja.left) / caja.width - 1;
                const y = 2 * (evento.clientY - caja.top) / caja.height - 1;
                if (x * x + y * y > 1) return null;
                const angulo = (Math.atan2(x, -y) / (2 * Math.PI) - giro / 360 + 1) % 1;
                return segmentos.find(({inicio, fin}) => angulo >= inicio && angulo < fin);
            }

            if (segmentos.length) {
                escena.hidden = false;
                pastel.addEventListener("pointermove", (evento) => mostrar(segmentoEn(evento)));
                pastel.addEventListener("pointerleave", () => mostrar(null));
                pastel.addEventListener("click", (evento) => seleccionar(segmentoEn(evento) ?? null));
                contenedor.querySelector(".centro-grafico").addEventListener("keydown", (evento) => {
                    if (evento.key === "Escape" && fijo) seleccionar(fijo);
                });
            }
        }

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
            centro.querySelector("[data-resumen-reportes]").replaceWith(resumen);
            iniciarResultados(resumen);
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
