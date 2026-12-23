"""Corrida directa desde México (CONGRESO_DIRECTO=1), sin el Worker egress-mx."""
import http.server
import threading

import pytest

from congreso import gaceta, red, votaciones_gaceta


class _Sitio(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.pedidas.append((self.path, self.headers["User-Agent"], self.headers["Authorization"]))
        codigo = {"/403": 403, "/429": 429, "/vueltas": 302}.get(self.path, 200)
        self.send_response(codigo)
        if codigo == 302:
            self.send_header("Location", self.path)
        self.end_headers()
        if codigo == 200:
            self.wfile.write(b"_Incapsula_Resource" if self.path == "/firewall" else b"bien")

    def log_message(self, *a):
        pass


@pytest.fixture
def sitio(tmp_path, monkeypatch):
    s = http.server.HTTPServer(("127.0.0.1", 0), _Sitio)
    s.pedidas = []
    s.base = f"http://127.0.0.1:{s.server_port}"
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setattr(red, "CACHE", tmp_path)
    monkeypatch.setattr(red, "PAUSA", 0)
    monkeypatch.setattr(red, "DIRECTO", True)
    monkeypatch.setattr(red, "VIA_MX", {"127.0.0.1"})
    yield s
    s.shutdown()
    s.server_close()


def test_directo_no_usa_el_worker_ni_se_hace_pasar_por_opencodice(sitio):
    assert red.obtener(sitio.base + "/x").contenido == b"bien"
    [(ruta, agente, autorizacion)] = sitio.pedidas
    assert ruta == "/x" and "OpenCodice" not in agente and autorizacion is None


@pytest.mark.parametrize("ruta", ["/403", "/429", "/vueltas", "/firewall"])
def test_directo_un_rechazo_no_se_reintenta(sitio, monkeypatch, ruta):
    monkeypatch.setattr(red.time, "sleep", lambda s: pytest.fail("no debe esperar para insistir") if s > 1 else None)
    with pytest.raises(red.Bloqueado):
        red.obtener(sitio.base + ruta)
    # urllib sigue unas vueltas antes de rendirse; los demás, una sola petición.
    assert len(sitio.pedidas) == 1 or ruta == "/vueltas"
    assert not red._ruta(sitio.base + ruta, None).exists()


def _gaceta_falsa(monkeypatch, tablas, responder):
    pedidas = []

    def obtener(url, datos=None, **kw):
        pedidas.append(url)
        return responder(url)
    monkeypatch.setattr(red, "obtener", obtener)
    monkeypatch.setattr(gaceta, "periodos", lambda pagina, leg: ["periodo"])
    monkeypatch.setattr(gaceta, "periodo", lambda pagina: [
        {"tabla": t, "url": t, "descripcion": "", "asunto": "", "fecha_sesion": "2026-12-10"} for t in tablas])
    return pedidas


def _pagina(url):
    if url.startswith("tabla"):
        raise red.Bloqueado(url)
    return red.Respuesta(url, b"", "2026-12-23T00:00:00Z", "0")


def test_nuevas_solo_pide_lo_que_falta(tmp_path, monkeypatch):
    carpeta = tmp_path / "votaciones/lxvi/diputados"
    carpeta.mkdir(parents=True)
    for clave in ("3or1-1", "3or1-2"):
        (carpeta / f"gaceta-{clave}.json").write_text('{"id": "gaceta-%s", "start_date": "2026-12-09"}' % clave)
    pedidas = _gaceta_falsa(monkeypatch, ["tabla3or1-1", "tabla3or1-2"], _pagina)
    r = votaciones_gaceta.construir(tmp_path, 66, nuevas=True)
    assert pedidas == [gaceta.URL_INDICE, "periodo"]
    assert r["votaciones"] == 0 and r["errores"] == [] and r["retiradas_de_la_fuente"] == 0


def test_un_rechazo_detiene_la_corrida(tmp_path, monkeypatch):
    pedidas = _gaceta_falsa(monkeypatch, ["tabla3or1-1", "tabla3or1-2", "tabla3or1-3"], _pagina)
    r = votaciones_gaceta.construir(tmp_path, 66, nuevas=True)
    assert [p for p in pedidas if p.startswith("tabla")] == ["tabla3or1-1"]
    assert len(r["errores"]) == 1 and "rechazó" in r["errores"][0]
