// M5: abre el Front en Chrome (DevTools Protocol) y comprueba que la ubicación
// con HTML se muestra como texto: sin <img> en el DOM y sin ningún alert().
const [, , puerto, url] = process.argv;
const pestaña = await (await fetch(`http://127.0.0.1:${puerto}/json/new?about:blank`, { method: "PUT" })).json();
const ws = new WebSocket(pestaña.webSocketDebuggerUrl);
await new Promise((ok) => ws.addEventListener("open", ok));
let id = 0; const pendientes = new Map(); const dialogos = [];
ws.addEventListener("message", ({ data }) => {
  const m = JSON.parse(data);
  if (m.id && pendientes.has(m.id)) { pendientes.get(m.id)(m.result); pendientes.delete(m.id); }
  if (m.method === "Page.javascriptDialogOpening") {
    dialogos.push(m.params.message);
    enviar("Page.handleJavaScriptDialog", { accept: true });
  }
});
const enviar = (method, params = {}) => new Promise((ok) => {
  pendientes.set(++id, ok); ws.send(JSON.stringify({ id, method, params }));
});
await enviar("Page.enable");
await enviar("Runtime.enable");
await enviar("Page.navigate", { url });
await new Promise((r) => setTimeout(r, 6000));  // carga + primera actualización del dashboard
const { result } = await enviar("Runtime.evaluate", { returnByValue: true, expression: `(() => {
  const fila = [...document.querySelectorAll("tr")].find((tr) => tr.cells[0]?.textContent === "WS-66");
  const celda = fila?.cells[1];
  return { textoVisible: celda?.textContent, htmlDeLaCelda: celda?.innerHTML,
           hijosElemento: celda?.children.length, imgEnLaPagina: document.querySelectorAll("img").length };
})()` });
console.log(JSON.stringify({ url, ...result.value, dialogosAlert: dialogos }, null, 2));
ws.close();
