"""SEC-12: no hay secretos en el repositorio (Issue #25, scripts/buscar_secretos.py).

En CI solo se revisan los ficheros versionados (actions/checkout descarga un
único commit). El historial completo se revisa a mano con --historial y el
resultado se anota en docs/release2/TEST_PLAN.md.
"""

from pathlib import Path
import subprocess
import sys
import unittest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

import buscar_secretos  # noqa: E402


def es_repositorio_git():
    return subprocess.run(["git", "rev-parse", "--git-dir"], cwd=RAIZ,
                          capture_output=True).returncode == 0


class PruebasBuscarSecretos(unittest.TestCase):
    def test_detecta_cada_tipo_de_secreto(self):
        # Se construyen al ejecutar para que este fichero no los contenga literalmente.
        muestras = {
            "clave privada PEM": "-----BEGIN " + "PRIVATE KEY-----\nMIIE...",
            "API key de OpenWeather": "https://api.openweathermap.org/data/2.5/weather?q=Alicante"
                                      "&appid=" + "0123456789abcdef" * 2,
            "token en variable de entorno": "WM_API_TOKEN" + "=" + "q7Zp2-xK9_vT4mLw8RbN",
            "token de GitHub": "gh" + "p_" + "A1b2C3d4E5" * 4,
            "token de Docker Hub": "dckr_" + "pat_" + "Zx9Yw8Vu7Ts6Rq5Po4Nm",
            "clave de acceso de AWS": "AK" + "IA" + "ABCDEFGH12345678",
        }
        for tipo, texto in muestras.items():
            with self.subTest(tipo=tipo):
                self.assertIn(tipo, [t for t, _ in buscar_secretos.buscar_en_texto(texto)])

    def test_no_confunde_configuracion_sin_valores(self):
        textos = [
            "WM_W_TOKEN=",                                    # .env.example
            "      WM_API_TOKEN: ${WM_API_TOKEN:-}",           # docker-compose.yml
            'token = leer_secreto("WM_W_TOKEN", args.token_fichero)',
            "OPENWEATHER_API_KEY=tu_api_key",                 # ejemplo corto en la documentación
            "Authorization: Bearer <WM_API_TOKEN>",
        ]
        for texto in textos:
            with self.subTest(texto=texto):
                self.assertEqual(buscar_secretos.buscar_en_texto(texto), [])

    def test_ficheros_que_no_deben_subirse(self):
        prohibidos = [".env", "certs/servidor.key", "certs/ca.pem", "data/ws_WS-04.cred",
                      "data/wm_w.token", "data/wm.db", "deploy/.env"]
        permitidos = [".env.example", "common/seguridad.py", "docs/release2/TEST_PLAN.md",
                      "WM_Registry/test/credenciales.test.js"]
        for ruta in prohibidos:
            with self.subTest(ruta=ruta):
                self.assertTrue(buscar_secretos.nombre_prohibido(ruta))
        for ruta in permitidos:
            with self.subTest(ruta=ruta):
                self.assertFalse(buscar_secretos.nombre_prohibido(ruta))

    @unittest.skipUnless(es_repositorio_git(), "No es un repositorio Git")
    def test_no_hay_secretos_en_los_ficheros_versionados(self):
        hallazgos = buscar_secretos.revisar_arbol()
        self.assertEqual(hallazgos, [], "\n".join(f"{d}: {t}" for d, t, _ in hallazgos))


if __name__ == "__main__":
    unittest.main()
