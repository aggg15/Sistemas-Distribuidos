"""Ciudad de cada estación para WM_W (Issue #20).

Fichero JSON {"WS-04": "Alicante,ES", "WS-05": "Madrid,ES"} que se puede
cambiar en cualquier momento (enunciado, p. 5, viñeta 1 y Nota):

- Desde el menú de WM_W: se escribe de forma atómica (fichero temporal y
  os.replace), así quien lo lea nunca ve un JSON a medias.
- Editándolo a mano: actuales() compara la fecha de modificación y el tamaño
  y lo vuelve a leer si han cambiado. El ciclo de WM_W la llama cada 4 s, así
  que el cambio surte efecto en la siguiente consulta sin reiniciar nada.

Si el fichero editado a mano tiene un error, se avisa y se siguen usando las
ciudades anteriores hasta que se corrija.
"""

import json
import logging
import os
from pathlib import Path
import threading
import time

LOG = logging.getLogger("WM_W")
MAX_CIUDAD = 100


def validar(datos):
    """Las entradas correctas del JSON y la lista de las que se descartan."""
    if not isinstance(datos, dict):
        raise ValueError("el fichero debe contener un objeto JSON {\"WS-04\": \"Ciudad\"}")
    buenas, malas = {}, []
    for ws_id, ciudad in datos.items():
        if (isinstance(ws_id, str) and ws_id.strip() and isinstance(ciudad, str)
                and 0 < len(ciudad.strip()) <= MAX_CIUDAD):
            buenas[ws_id.strip()] = ciudad.strip()
        else:
            malas.append(ws_id)
    return buenas, malas


class Localizaciones:
    def __init__(self, ruta):
        self.ruta = Path(ruta)
        self._ciudades = {}
        self._firma = None    # (mtime_ns, tamaño) de la última versión leída
        self._error = None    # último error de lectura, para avisar una sola vez
        self._lock = threading.Lock()
        self.actuales()

    def _firma_actual(self):
        try:
            estado = self.ruta.stat()
        except FileNotFoundError:
            return None
        return estado.st_mtime_ns, estado.st_size

    def actuales(self):
        """Copia de {ws_id: ciudad}. Relee el fichero si ha cambiado desde la última vez."""
        with self._lock:
            firma = self._firma_actual()
            if firma != self._firma:
                self._recargar(firma)
            return dict(self._ciudades)

    def _recargar(self, firma):
        if firma is None:
            if self._firma is not None:
                LOG.warning("%s ya no existe: ninguna estación tiene ciudad", self.ruta)
            self._ciudades, self._firma, self._error = {}, None, None
            return
        try:
            buenas, malas = validar(json.loads(self.ruta.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError) as error:
            # Puede estar a medio guardar o tener un error de sintaxis: se
            # siguen usando las ciudades anteriores y se avisa una sola vez.
            texto = str(error)
            if texto != self._error:
                LOG.warning("No se puede leer %s (%s): se mantienen las ciudades anteriores",
                            self.ruta, texto)
                self._error = texto
            self._firma = firma
            return
        if malas:
            LOG.warning("Entradas no válidas en %s, se ignoran: %s", self.ruta,
                        ", ".join(map(str, malas)))
        if self._firma is not None and buenas != self._ciudades:
            LOG.info("Localizaciones actualizadas desde %s", self.ruta, extra={"color": "cian"})
        self._ciudades, self._firma, self._error = buenas, firma, None

    def asignar(self, ws_id, ciudad):
        ws_id, ciudad = ws_id.strip(), ciudad.strip()
        if not ws_id or not 0 < len(ciudad) <= MAX_CIUDAD:
            raise ValueError("ID de estación o ciudad no válidos")
        with self._lock:
            self._recargar_si_cambio()
            ciudades = {**self._ciudades, ws_id: ciudad}
            self._guardar(ciudades)

    def quitar(self, ws_id):
        """False si la estación no tenía ciudad."""
        with self._lock:
            self._recargar_si_cambio()
            if ws_id not in self._ciudades:
                return False
            ciudades = dict(self._ciudades)
            del ciudades[ws_id]
            self._guardar(ciudades)
            return True

    def _recargar_si_cambio(self):
        # Antes de escribir: no pisar un cambio hecho a mano en el fichero.
        firma = self._firma_actual()
        if firma != self._firma:
            self._recargar(firma)

    def _guardar(self, ciudades):
        """Llamar con el lock tomado. Escritura atómica: temporal y os.replace."""
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        temporal = self.ruta.with_suffix(self.ruta.suffix + ".tmp")
        texto = json.dumps(dict(sorted(ciudades.items())), ensure_ascii=False, indent=2)
        for intento in range(3):
            try:
                temporal.write_text(texto + "\n", encoding="utf-8")
                os.replace(temporal, self.ruta)
                break
            except OSError:
                # En Windows, un editor o el antivirus pueden tener el fichero
                # abierto un instante: se reintenta antes de dar el error.
                if intento == 2:
                    raise
                time.sleep(0.05)
        self._ciudades = dict(ciudades)
        self._firma = self._firma_actual()
        self._error = None
