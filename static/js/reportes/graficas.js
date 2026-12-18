window.ReportesGraficas = (() => {
    const colores = ["#d69728", "#416bb3", "#218ba6", "#16836a", "#c55064", "#7764a6", "#657791"];
    const tonos = new Map([
        ["pendientes", colores[0]], ["autorizados para despacho", colores[1]],
        ["en ruta", colores[2]], ["entregados", colores[3]], ["cancelados", colores[4]],
        ["otros", colores[6]], ["otros estados registrados", colores[6]],
    ]);
    const numero = new Intl.NumberFormat("es-CO");
    const porcentaje = new Intl.NumberFormat("es-CO", {maximumFractionDigits: 1});
    const reducir = matchMedia("(prefers-reduced-motion: reduce)");
    const instancias = new Map();
    const contadores = new WeakMap();

    function contar(elemento, anterior = 0) {
        const final = Number(elemento.dataset.contador);
        if (!/^-?\d+(?:\.\d+)?$/.test(elemento.dataset.contador) || !Number.isFinite(final)) return;
        const texto = elemento.textContent;
        const decimals = texto.includes(",") ? texto.split(",").at(-1).length : 0;
        const formato = new Intl.NumberFormat("es-CO", {minimumFractionDigits: decimals, maximumFractionDigits: decimals});
        const control = {valor: anterior};
        contadores.set(elemento, control);
        if (reducir.matches || anterior === final) {
            control.valor = final;
            return;
        }
        const inicio = performance.now();
        elemento.textContent = formato.format(anterior);
        function cuadro(ahora) {
            if (contadores.get(elemento) !== control || !elemento.isConnected) return;
            const avance = Math.min(1, (ahora - inicio) / 450);
            control.valor = anterior + (final - anterior) * (1 - (1 - avance) ** 3);
            elemento.textContent = avance < 1 && !reducir.matches ? formato.format(control.valor) : texto;
            if (avance < 1 && !reducir.matches) requestAnimationFrame(cuadro);
            else control.valor = final;
        }
        requestAnimationFrame(cuadro);
    }

    function preparar(figura) {
        const dona = figura.querySelector(".reporte-grafica-dona");
        const anillo = figura.querySelector(".reporte-grafica-anillo");
        const detalle = figura.querySelector(".reporte-grafica-detalle");
        const centro = figura.querySelector("[data-grafica-total]");
        const leyenda = figura.querySelector(".reporte-grafica-leyenda");
        const filas = [...leyenda.querySelectorAll("[data-cantidad]")];
        const total = filas.reduce((suma, fila) => suma + Number(fila.dataset.cantidad), 0);
        const barras = filas.length > 6 || !window.echarts;
        let estado = instancias.get(figura);
        if (!estado) {
            estado = {items: [], actual: null, seleccionado: null, total: 0};
            instancias.set(figura, estado);
            figura.addEventListener("keydown", (e) => {
                if (e.key === "Escape") seleccionar(estado, null);
            });
        }
        const previos = new Map(estado.items.map(item => [item.id, item.fraccion]));
        const anterior = contadores.get(centro)?.valor ?? estado.total;
        estado.total = total;
        estado.detalle = detalle;
        estado.actual = null;
        estado.reposo = total ? "Selecciona un estado para destacarlo." : "No hay pedidos en el período seleccionado.";
        if (barras && total) estado.reposo = numero.format(total) + " pedidos en total.";
        figura.classList.toggle("reporte-grafica-barras", barras);
        dona.hidden = barras;
        centro.dataset.contador = String(total);
        centro.textContent = numero.format(total);
        if (!barras) contar(centro, anterior);
        detalle.hidden = false;

        estado.items = filas.map((fila, indice) => {
            const etiqueta = fila.querySelector("[data-grafica-etiqueta]").textContent.trim();
            const id = etiqueta.toLowerCase();
            const valor = Number(fila.dataset.cantidad);
            const fraccion = total ? valor / total : 0;
            const color = tonos.get(id) ?? colores[indice % colores.length];
            const celda = fila.querySelector("[data-grafica-porcentaje]");
            const proporcion = celda.textContent.trim() || porcentaje.format(fraccion * 100) + " %";
            celda.textContent = proporcion;
            fila.querySelector("[data-grafica-cantidad]").textContent = numero.format(valor);
            fila.style.setProperty("--grafica-color", color);

            const boton = document.createElement("button");
            boton.type = "button";
            boton.append(...fila.childNodes);
            fila.append(boton);
            const item = {id, etiqueta, valor, fraccion, color, proporcion, fila, boton, indice};
            if (barras) {
                const pista = document.createElement("span");
                pista.className = "reporte-grafica-pista";
                pista.setAttribute("aria-hidden", "true");
                const barra = document.createElement("span");
                barra.style.width = (fraccion * 100) + "%";
                pista.append(barra);
                boton.append(pista);
                if (!reducir.matches && barra.animate) {
                    barra.animate([
                        {width: ((previos.get(id) ?? 0) * 100) + "%"},
                        {width: (fraccion * 100) + "%"},
                    ], {duration: 440, easing: "ease-out"});
                }
            }
            boton.addEventListener("pointerenter", () => resaltar(estado, item, true));
            boton.addEventListener("pointerleave", () => resaltar(estado, null));
            boton.addEventListener("focus", () => resaltar(estado, item, true));
            boton.addEventListener("blur", () => resaltar(estado, null));
            boton.addEventListener("click", () => seleccionar(estado, item));
            return item;
        });

        if (barras) liberarGrafica(estado);
        else {
            if (!estado.chart) {
                estado.chart = window.echarts.init(anillo, null, {renderer: "svg"});
                estado.observador = new ResizeObserver(() => estado.chart?.resize());
                estado.observador.observe(anillo);
                estado.chart.on("mouseover", ({dataIndex}) => resaltar(estado, estado.items[dataIndex], false, true));
                estado.chart.on("globalout", () => resaltar(estado, null));
                estado.chart.on("click", ({dataIndex}) => seleccionar(estado, estado.items[dataIndex]));
                estado.chart.getZr().on("click", evento => {
                    if (!evento.target) seleccionar(estado, null);
                });
            }
            estado.chart.setOption({
                animation: !reducir.matches,
                animationDuration: 620,
                animationDurationUpdate: 460,
                animationEasing: "cubicOut",
                animationEasingUpdate: "cubicInOut",
                tooltip: {
                    trigger: "item", renderMode: "html", appendToBody: true,
                    backgroundColor: "#172d4b", borderWidth: 0, padding: [9, 12],
                    textStyle: {color: "#f8fafc", fontSize: 12},
                    formatter: ({dataIndex}) => {
                        const item = estado.items[dataIndex];
                        if (!item) return "";
                        const contenido = document.createElement("div");
                        const titulo = document.createElement("strong");
                        titulo.textContent = item.etiqueta;
                        const valor = document.createElement("div");
                        valor.textContent = numero.format(item.valor) + " pedidos · " + item.proporcion;
                        contenido.append(titulo, valor);
                        return contenido;
                    },
                },
                series: [{
                    id: "estados", type: "pie", radius: ["66%", "97%"], minAngle: 0,
                    stillShowZeroSum: false, label: {show: false}, labelLine: {show: false},
                    animationType: "expansion", animationTypeUpdate: "transition",
                    itemStyle: {borderRadius: 5},
                    emphasis: {scale: false, focus: "self", itemStyle: {opacity: 1}},
                    blur: {itemStyle: {opacity: .45}},
                    data: estado.items.map(({id, etiqueta, valor, color}) => ({
                        id, name: etiqueta, value: valor, itemStyle: {color},
                    })),
                }],
            });
        }
        if (!estado.items.some(item => item.id === estado.seleccionado)) estado.seleccionado = null;
        sincronizar(estado);
        resaltar(estado, null);
    }

    function liberarGrafica(estado) {
        estado.observador?.disconnect();
        estado.chart?.dispose();
        estado.chart = null;
    }

    function sincronizar(estado) {
        for (const item of estado.items) item.boton.setAttribute("aria-pressed", String(item.id === estado.seleccionado));
    }

    function resaltar(estado, item, tooltip = false, desdeGrafica = false) {
        const activo = item ?? estado.items.find(opcion => opcion.id === estado.seleccionado);
        estado.actual = activo?.id ?? null;
        for (const opcion of estado.items) opcion.fila.classList.toggle("es-activo", opcion === activo);
        estado.detalle.textContent = activo
            ? `${activo.etiqueta} · ${numero.format(activo.valor)} pedidos · ${activo.proporcion}`
            : estado.reposo;
        if (!estado.chart) return;
        estado.chart.dispatchAction({type: "downplay", seriesIndex: 0});
        if (activo?.valor) estado.chart.dispatchAction({type: "highlight", seriesIndex: 0, dataIndex: activo.indice});
        if (tooltip && activo?.valor) {
            estado.chart.dispatchAction({type: "showTip", seriesIndex: 0, dataIndex: activo.indice});
        } else if (!desdeGrafica) estado.chart.dispatchAction({type: "hideTip"});
    }

    function seleccionar(estado, item) {
        estado.seleccionado = estado.seleccionado === item?.id ? null : item?.id ?? null;
        sincronizar(estado);
        resaltar(estado, null);
    }

    function iniciar(contenedor = document) {
        for (const [figura, estado] of instancias) {
            if (figura.isConnected) continue;
            liberarGrafica(estado);
            instancias.delete(figura);
        }
        contenedor.querySelectorAll("[data-grafica-reporte]").forEach(figura => {
            if (!instancias.has(figura)) preparar(figura);
        });
        contenedor.querySelectorAll("[data-contador]").forEach(elemento => {
            if (!contadores.has(elemento)) contar(elemento);
        });
    }

    function actualizarResumen(anterior, nuevo) {
        const figura = anterior.querySelector("[data-grafica-reporte]");
        const reemplazo = nuevo.querySelector("[data-grafica-reporte]");
        const valores = new Map([...anterior.querySelectorAll("[data-contador-clave]")].map(elemento => [
            elemento.dataset.contadorClave, contadores.get(elemento)?.valor ?? Number(elemento.dataset.contador),
        ]));
        if (figura && reemplazo && instancias.has(figura)) {
            figura.querySelector(".reporte-grafica-leyenda").replaceChildren(
                ...reemplazo.querySelector(".reporte-grafica-leyenda").childNodes
            );
            reemplazo.replaceWith(figura);
        }
        anterior.replaceWith(nuevo);
        if (figura?.isConnected && instancias.has(figura)) preparar(figura);
        nuevo.querySelectorAll("[data-contador-clave]").forEach(elemento => {
            contar(elemento, valores.get(elemento.dataset.contadorClave) ?? 0);
        });
        iniciar(nuevo);
    }

    if (window.AppPageLifecycle) window.AppPageLifecycle.onPageLoad(() => iniciar());
    else iniciar();

    return {iniciar, actualizarResumen};
})();
