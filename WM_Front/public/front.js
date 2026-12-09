"use strict";
// Dashboard del Front (Issue #23): cada 2 s pide a API_Central v1 (a través
// del servidor del Front) estaciones, operarios, clima, alertas y mensajes, y
// lo pinta. Todo el texto se inserta con textContent, nunca como HTML: una
// ubicación, una ciudad o un mensaje no pueden inyectar código.
//
// Las funciones que solo transforman datos (textos, filtros) no tocan el DOM:
// se exportan al final para probarlas con node --test.

const INTERVALO_MS = 2000;
// Sin lecturas de WM_W en este tiempo se considera que WM_W no está enviando.
const WM_W_CADUCA_MS = 15000;

const MOTIVOS_FS = { BLOQUEO: "bloqueo manual", CLAVE_REVOCADA: "clave revocada", CLIMA: "alerta climática" };

// --- Textos (sin DOM) -------------------------------------------------------

function fecha(texto) {
  if (!texto) return "—";
  const instante = new Date(texto);
  return Number.isNaN(instante.getTime()) ? String(texto) : instante.toLocaleString("es-ES");
}

function numero(valor, decimales) {
  return typeof valor === "number" ? valor.toFixed(decimales) : "—";
}

function textoEstado(estacion) {
  const motivo = MOTIVOS_FS[estacion.motivo_fuera_servicio];
  return motivo ? `${estacion.estado.replace("_", " ")} (${motivo})` : String(estacion.estado || "—").replace("_", " ");
}

function textoConexion(estacion) {
  if (estacion.conectada) return { texto: "Conectada", clase: "si" };
  return { texto: estacion.ultima_conexion ? `Última: ${fecha(estacion.ultima_conexion)}` : "Nunca",
    clase: "no" };
}

function textoRegistro(registro) {
  if (!registro) return { texto: "—", clase: "" };
  if (registro.estado === "BAJA") return { texto: `Baja (${fecha(registro.fecha_baja)})`, clase: "no" };
  return { texto: registro.fecha_alta ? `Alta (${fecha(registro.fecha_alta)})` : "Alta", clase: "si" };
}

// Solo si hay clave vigente y cuándo se emitió: el valor nunca llega al Front.
function textoClave(clave) {
  if (!clave) return { texto: "—", clase: "" };
  if (clave.revocada) return { texto: "Revocada (falta reautenticar)", clase: "no" };
  if (clave.vigente) return { texto: `Vigente desde ${fecha(clave.emitida)}`, clase: "si" };
  return { texto: "Sin autenticar", clase: "" };
}

function textoAlerta(alerta) {
  if (!alerta || !alerta.activa) return { texto: "No", clase: "si" };
  const detalle = alerta.detalle || {};
  const partes = [detalle.motivo, detalle.ciudad,
    typeof detalle.temperatura_c === "number" ? `${detalle.temperatura_c.toFixed(1)} °C` : null];
  return { texto: `Activa: ${partes.filter(Boolean).join(", ") || "sin detalle"}`, clase: "no" };
}

// Lo que CENTRAL escribe sobre WM_W: alertas, cancelaciones y peticiones rechazadas.
function mensajesWmW(eventos) {
  return eventos.filter((evento) => /clim|WM_W/i.test(evento.texto || ""));
}

function errores(eventos) {
  return eventos.filter((evento) => ["WARNING", "ERROR", "CRITICAL"].includes(evento.nivel));
}

// true: WM_W envía lecturas; false: dejó de enviarlas; null: aún no ha enviado ninguna.
function estadoWmW(lecturas, ahora = Date.now()) {
  const fechas = lecturas.map((l) => new Date(l.recibida).getTime()).filter((t) => !Number.isNaN(t));
  if (fechas.length === 0) return null;
  return ahora - Math.max(...fechas) <= WM_W_CADUCA_MS;
}

// --- Pintado (DOM) ----------------------------------------------------------

function crear(etiqueta, clase, texto) {
  const elemento = document.createElement(etiqueta);
  if (clase) elemento.className = clase;
  if (texto !== undefined && texto !== null) elemento.textContent = String(texto);
  return elemento;
}

function etiqueta({ texto, clase }) {
  return crear("span", `etiqueta ${clase}`, texto);
}

function celda(contenido, clase) {
  const td = crear("td", clase || "");
  if (contenido instanceof Node) td.append(contenido);
  else td.textContent = contenido ?? "—";
  return td;
}

function filas(cuerpo, elementos, columnas, vacio, pintarFila) {
  if (elementos.length === 0) {
    const td = crear("td", "vacio", vacio);
    td.colSpan = columnas;
    const tr = crear("tr");
    tr.append(td);
    cuerpo.replaceChildren(tr);
    return;
  }
  cuerpo.replaceChildren(...elementos.map((elemento) => {
    const tr = crear("tr");
    tr.append(...pintarFila(elemento));
    return tr;
  }));
}

function pintarEstaciones(estaciones) {
  filas(document.getElementById("estaciones"), estaciones, 9, "No hay estaciones dadas de alta",
    (e) => [
      celda(e.ws_id), celda(e.ubicacion),
      celda(crear("span", `estado ${e.estado || ""}`, textoEstado(e))),
      celda(etiqueta(textoConexion(e))), celda(etiqueta(textoRegistro(e.registro))),
      celda(etiqueta(textoClave(e.clave))),
      celda(etiqueta(e.incidencia ? { texto: e.incidencia, clase: "no" } : { texto: "OK", clase: "si" })),
      celda(etiqueta(textoAlerta(e.alerta_clima))), celda(numero(e.volumen_total_l, 1), "num"),
    ]);
  const cuenta = {};
  for (const e of estaciones) cuenta[e.estado] = (cuenta[e.estado] || 0) + 1;
  document.getElementById("resumen").textContent = Object.entries(cuenta)
    .map(([estado, n]) => `${n} ${estado.replace("_", " ").toLowerCase()}`).join(" · ");
}

function pintarRiegos(estaciones) {
  const enCurso = estaciones.filter((e) => e.riego);
  filas(document.getElementById("riegos"), enCurso, 7, "Ningún riego en curso", ({ ws_id: wsId, riego }) => [
    celda(wsId), celda(`#${riego.riego_id}`), celda(riego.origen), celda(riego.fo_id || "—"),
    celda(numero(riego.caudal_lpm, 1), "num"), celda(numero(riego.volumen_l, 1), "num"),
    celda(riego.segundos ?? "—", "num"),
  ]);
}

function pintarOperarios(operarios) {
  filas(document.getElementById("operarios"), operarios, 5, "No hay operarios dados de alta", (o) => [
    celda(o.fo_id), celda(o.nombre), celda(fecha(o.ultima_actividad)), celda(o.total_riegos, "num"),
    celda(o.riegos_en_curso.length
      ? o.riegos_en_curso.map((r) => `${r.ws_id} (#${r.riego_id})`).join(", ") : "—"),
  ]);
}

function pintarClima(estaciones, lecturas) {
  const porEstacion = new Map(lecturas.map((l) => [l.ws_id, l]));
  // Todas las estaciones con lectura o con alerta (puede haber alerta sin lectura reciente).
  const visibles = estaciones.filter((e) => porEstacion.has(e.ws_id) || e.alerta_clima?.activa);
  filas(document.getElementById("clima"), visibles, 6, "WM_W aún no ha enviado lecturas", (e) => {
    const lectura = porEstacion.get(e.ws_id) || {};
    return [celda(e.ws_id), celda(lectura.ciudad || e.alerta_clima?.detalle?.ciudad || "—"),
      celda(numero(lectura.temperatura_c, 1), "num"), celda(lectura.condicion || "—"),
      // Sin datos de OpenWeather: WM_W lo comunica a API_Central con el error.
      lectura.error
        ? celda(etiqueta({ texto: "Sin datos (OpenWeather)", clase: "no" }))
        : celda(lectura.recibida ? new Date(lectura.recibida).toLocaleTimeString("es-ES") : "—"),
      celda(etiqueta(textoAlerta(e.alerta_clima)))];
  });
  const alertas = estaciones.filter((e) => e.alerta_clima?.activa).length;
  document.getElementById("resumen-clima").textContent =
    alertas ? `${alertas} con alerta` : "sin alertas";
}

function pintarLista(id, eventos, vacio) {
  const lista = document.getElementById(id);
  if (eventos.length === 0) {
    lista.replaceChildren(crear("li", "vacio", vacio));
    return;
  }
  // Los más recientes arriba.
  lista.replaceChildren(...eventos.slice().reverse().map((e) => crear("li", e.nivel, e.texto)));
}

function pintarAuditoria(datos) {
  const seccion = document.getElementById("seccion-auditoria");
  // GET /api/v1/auditoria llega con el Issue #18: mientras tanto no se muestra.
  seccion.hidden = datos === null;
  if (datos === null) return;
  const registros = (datos.auditoria || datos.eventos || []).slice(0, 20);
  filas(document.getElementById("auditoria"), registros, 5, "Sin registros", (r) => [
    celda(fecha(r.fecha)), celda([r.origen_tipo, r.origen_id].filter(Boolean).join(" ")),
    celda(r.ip || "—"), celda(r.accion),
    celda(etiqueta({ texto: r.resultado, clase: r.resultado === "OK" ? "si" : "no" })),
  ]);
}

function indicador(id, ok, titulo) {
  const elemento = document.getElementById(id);
  elemento.classList.toggle("ok", ok === true);
  elemento.classList.toggle("ko", ok === false);
  elemento.title = titulo;
}

function avisar(texto) {
  const aviso = document.getElementById("aviso");
  aviso.hidden = !texto;
  aviso.textContent = texto || "";
}

// La auditoría (#18) puede no existir aún: tras un 404 se vuelve a probar cada
// 30 s, no cada 2 s, para no llenar la consola del navegador de errores.
const REINTENTO_AUDITORIA_MS = 30000;
let auditoriaNoAntesDe = 0;

async function pedirAuditoria() {
  if (Date.now() < auditoriaNoAntesDe) return null;
  const datos = await pedir("/auditoria", true).catch(() => null);
  if (datos === null) auditoriaNoAntesDe = Date.now() + REINTENTO_AUDITORIA_MS;
  return datos;
}

async function pedir(ruta, opcional = false) {
  const respuesta = await fetch(`/api/v1${ruta}`, { cache: "no-store" });
  if (opcional && respuesta.status === 404) return null;
  const datos = await respuesta.json().catch(() => ({}));
  if (!respuesta.ok) throw new Error(datos.error || `HTTP ${respuesta.status}`);
  return datos;
}

async function actualizar() {
  try {
    const [estado, estaciones, operarios, clima, eventos, auditoria] = await Promise.all([
      pedir("/estado"), pedir("/estaciones"), pedir("/operarios"), pedir("/clima"),
      pedir("/eventos"), pedirAuditoria(),
    ]);
    const listaEstaciones = estaciones.estaciones || [];
    const lecturas = clima.clima || [];
    const listaEventos = eventos.eventos || [];
    pintarEstaciones(listaEstaciones);
    pintarRiegos(listaEstaciones);
    pintarOperarios(operarios.operarios || []);
    pintarClima(listaEstaciones, lecturas);
    pintarLista("mensajes-wmw", mensajesWmW(listaEventos), "Sin mensajes de WM_W");
    pintarLista("errores", errores(listaEventos), "Sin errores ni avisos");
    pintarLista("eventos", listaEventos, "Sin mensajes");
    pintarAuditoria(auditoria);

    const kafka = estado.kafka || {};
    const wmw = estadoWmW(lecturas);
    indicador("ind-api", true, "API_Central responde");
    indicador("ind-kafka", kafka.conectado === true,
      kafka.conectado ? `Conectada a ${kafka.broker || "Kafka"}` : "CENTRAL sin conexión con Kafka");
    indicador("ind-wmw", wmw, wmw === null ? "WM_W aún no ha enviado lecturas"
      : (wmw ? "WM_W envía lecturas" : "WM_W ha dejado de enviar lecturas"));
    avisar(kafka.conectado === false
      ? "CENTRAL no tiene conexión con Kafka: no se pueden coordinar riegos." : "");
    document.getElementById("actualizado").textContent =
      `Actualizado ${new Date().toLocaleTimeString("es-ES")}`;
  } catch (fallo) {
    // Se conservan los últimos datos y se avisa de que pueden estar desfasados.
    indicador("ind-api", false, fallo.message);
    indicador("ind-kafka", null, "Desconocido");
    indicador("ind-wmw", null, "Desconocido");
    avisar(`Sin conexión con API_Central (${fallo.message}). Los datos mostrados pueden estar desactualizados.`);
  }
}

if (typeof document !== "undefined") {
  actualizar();
  setInterval(actualizar, INTERVALO_MS);
}

if (typeof module !== "undefined") {
  module.exports = { textoEstado, textoConexion, textoRegistro, textoClave, textoAlerta,
    mensajesWmW, errores, estadoWmW };
}
