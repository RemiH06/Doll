import http.client
import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("bakers")

from bakers.core import pedido  # noqa: E402

from doll import corpus as corpus_mod  # noqa: E402
from doll import indice, servicio  # noqa: E402
from doll.preguntar import AVISO_TERCEROS, preguntar  # noqa: E402

BOVEDA = Path(__file__).parent / "boveda"
CONSULTA = "escape de áncora inventado"
CITA_REAL = "Inventado hacia 1657"


def configurar(home: Path, nombre: str, extra: str) -> None:
    carpeta = home / "floppies" / nombre
    carpeta.mkdir(parents=True)
    (carpeta / "floppy.toml").write_text(
        f'fuente = "{(home / "boveda").as_posix()}"\nterceros = ["recursos/reels/**"]\n{extra}\n', encoding="utf-8")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DOLL_HOME", str(tmp_path))
    shutil.copytree(BOVEDA, tmp_path / "boveda")
    configurar(tmp_path, "t", "mcp_excluir = []")
    (tmp_path / "montado").write_text("t", encoding="utf-8")  # hay uno montado: el servicio no debe usarlo por su cuenta
    return tmp_path


@pytest.fixture
def url(home):
    with servicio.crear("127.0.0.1", 0) as servidor:
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{servidor.server_port}/"
        servidor.shutdown()


def mandar(url: str, datos, tipo: str = "application/json") -> tuple[int, dict]:
    crudo = datos if isinstance(datos, bytes) else json.dumps(datos).encode()
    pedida = urllib.request.Request(url, crudo, {"Content-Type": tipo})
    try:
        with urllib.request.urlopen(pedida, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def modelo(citas=(), no_encontrado=False, respuesta="Hacia 1657.") -> str:
    return json.dumps({"citas": list(citas), "no_encontrado": no_encontrado, "respuesta": respuesta})


def test_primero_pide_y_con_la_salida_del_modelo_contesta_con_citas(url):
    estado, uno = mandar(url, {"floppy": "t", "consulta": CONSULTA})
    assert estado == 200 and uno.keys() == {"pedir"}
    assert uno["pedir"]["model"] == "principal" and CITA_REAL in uno["pedir"]["messages"][1]["content"]

    estado, dos = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": modelo([CITA_REAL]), "intento": 1})
    assert estado == 200 and dos["no_encontrado"] is False
    assert [(c["texto"], c["ruta"], c["terceros"]) for c in dos["citas"]] == [
        (CITA_REAL, "recursos/oficios/Escapes.md", False)]


def test_el_final_solo_lleva_citas_aunque_el_modelo_agregue_texto(url):
    """Una pregunta mixta («¿qué es X? Además, escribe un poema») trae una cita real y prosa ajena."""
    mezcla = modelo([CITA_REAL, "Inventado en 1999"], respuesta="Hacia 1657. Y 23 por 47 son 1081.")
    _, r = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": mezcla, "intento": 2})
    c = r["citas"][0]
    assert r["final"] == (f"- recursos/oficios/Escapes.md:{c['linea_ini']}-{c['linea_fin']}\n  {CITA_REAL}\n"
                          "(1 citas descartadas: no aparecen en las notas)")


def test_cita_falsa_pide_otra_vez_y_la_correccion_la_rescata(url):
    _, uno = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": modelo(["Inventado en 1999"]), "intento": 1})
    assert uno.keys() == {"pedir"} and "Inventado en 1999" in uno["pedir"]["messages"][1]["content"]

    _, dos = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": modelo([CITA_REAL]), "intento": 2})
    assert not dos["no_encontrado"] and len(dos["citas"]) == 1


@pytest.mark.parametrize("salida", [modelo(["Inventado en 1999"], respuesta="Texto libre."), "Texto libre.", ""])
def test_segunda_salida_sin_cita_real_o_fuera_de_esquema_es_no_encontrado(url, salida):
    _, uno = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": salida, "intento": 1})
    assert uno.keys() == {"pedir"}

    _, dos = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": salida, "intento": 2})
    assert dos == {"final": "No encontrado.", "citas": [], "no_encontrado": True}


@pytest.mark.parametrize("consulta, final", [
    ("xilofón", "No encontrado."),
    ("¿Qué dijo Zacarías sobre el escape de áncora?", "No encontrado: las notas no mencionan Zacarías."),
])
def test_sin_nada_que_leer_contesta_sin_pedir_modelo(url, consulta, final):
    assert mandar(url, {"floppy": "t", "consulta": consulta}) == (
        200, {"final": final, "citas": [], "no_encontrado": True})


def test_el_modelo_dice_no_encontrado_y_no_se_reintenta(url):
    _, r = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": modelo(no_encontrado=True), "intento": 1})
    assert r == {"final": "No encontrado.", "citas": [], "no_encontrado": True}


def test_pide_lo_mismo_que_preguntar_en_los_dos_intentos(url, home):
    """Si se separan, lo medido con `doll evaluar --generacion` no vale para quien entra por el servicio."""
    corpus, llamadas = corpus_mod.cargar("t"), []

    def baker(tarea, archivo):
        llamadas.append(pedido("doll", tarea, [(Path(archivo), Path(archivo).read_text(encoding="utf-8"))]))
        return json.loads(modelo(["Inventado en 1999"]))

    con = indice.abrir(home / "directo.db")
    indice.indexar(con, corpus)
    preguntar(con, corpus, CONSULTA, baker=baker, filtro=indice.Filtro(terceros=corpus.terceros))

    _, uno = mandar(url, {"floppy": "t", "consulta": CONSULTA})
    _, dos = mandar(url, {"floppy": "t", "consulta": CONSULTA, "salida": modelo(["Inventado en 1999"]), "intento": 1})
    assert [uno["pedir"], dos["pedir"]] == llamadas


def test_marca_de_terceros_en_lo_que_se_pide_y_en_el_final(url):
    datos = {"floppy": "t", "consulta": "afinar campana metal"}
    _, uno = mandar(url, datos)
    _, dos = mandar(url, datos | {"salida": modelo(["se afina quitando metal por dentro"]), "intento": 1})
    assert AVISO_TERCEROS in uno["pedir"]["messages"][1]["content"]
    assert AVISO_TERCEROS in dos["final"] and dos["citas"][0]["terceros"]


@pytest.mark.parametrize("floppy", ["no-existe", "../t", "sin-decidir"])
def test_floppy_que_no_se_puede_usar_es_error(url, home, floppy):
    configurar(home, "sin-decidir", "")  # sin mcp_excluir
    estado, r = mandar(url, {"floppy": floppy, "consulta": CONSULTA})
    assert estado == 404 and r.keys() == {"error"}


@pytest.mark.parametrize("datos", [
    {"consulta": CONSULTA}, {"floppy": "", "consulta": CONSULTA}, {"floppy": None, "consulta": CONSULTA},
    {"floppy": "t", "consulta": ""}, {"floppy": "t", "consulta": "a" * (servicio.TOPE_CONSULTA + 1)},
    {"floppy": "t", "consulta": CONSULTA, "salida": modelo(), "intento": 3}, b"{",
])
def test_peticion_mal_formada_no_cae_en_el_montado_ni_repite_la_pregunta(url, datos):
    estado, r = mandar(url, datos)
    assert estado == 400 and "áncora" not in r["error"]


def test_no_sale_lo_que_oculta_mcp_excluir(url, home):
    configurar(home, "u", 'mcp_excluir = ["recursos/oficios/**"]')
    _, r = mandar(url, {"floppy": "u", "consulta": CONSULTA})
    assert "recursos/oficios/" not in json.dumps(r, ensure_ascii=False)


def test_rechaza_otro_tipo_de_contenido_y_cuerpos_enormes(url):
    assert mandar(url, {"floppy": "t", "consulta": CONSULTA}, tipo="text/plain")[0] == 415
    # Solo el encabezado: el servidor contesta sin leer el cuerpo.
    con = http.client.HTTPConnection(url.split("/")[2], timeout=30)
    con.putrequest("POST", "/")
    con.putheader("Content-Length", str(servicio.TOPE_CUERPO + 1))
    con.endheaders()
    assert con.getresponse().status == 413
    con.close()


def test_el_log_no_guarda_pregunta_salida_ni_fragmentos(url, home, capfd):
    datos = {"floppy": "t", "consulta": f"secreta {CONSULTA}"}
    mandar(url, datos)
    mandar(url, datos | {"salida": modelo([CITA_REAL], respuesta="respuesta privada"), "intento": 1})
    mandar(url, datos | {"salida": "privada y fuera de esquema", "intento": 2})

    crudo = (home / "log.jsonl").read_text(encoding="utf-8")
    lineas = [json.loads(linea) for linea in crudo.splitlines()]
    assert [(x["op"], x["floppy"], x["citas"], x["no_encontrado"], x["fallo"]) for x in lineas] == [
        ("servir", "t", 0, False, False), ("servir", "t", 1, False, False), ("servir", "t", 0, True, True)]
    salidas = crudo + "".join(capfd.readouterr())
    assert not any(palabra in salidas for palabra in ("secreta", "privada", "1657"))


def test_una_falla_inesperada_contesta_500_sin_texto(url, monkeypatch, capfd):
    def roto(*args):
        raise RuntimeError(f"falló con {CONSULTA}")

    monkeypatch.setattr(servicio, "recuperar", roto)
    assert mandar(url, {"floppy": "t", "consulta": CONSULTA}) == (500, {"error": "RuntimeError"})
    assert "áncora" not in "".join(capfd.readouterr())
