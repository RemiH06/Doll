"""Servicio HTTP para quien llama al modelo con su propio turno (Wicker): Doll busca, arma y verifica, y nunca genera.

Una sola ruta, `POST /`. Con `{floppy, consulta}` contesta `{pedir: cuerpo del chat}`; con `{floppy, consulta, salida,
intento}`, donde `salida` es el texto que dio el modelo e `intento` cuál fue (1 o 2), contesta `{final, citas,
no_encontrado}` o un segundo y último `{pedir}`. Sin resultados en la búsqueda, `final` sale desde la primera llamada.

`final` son solo las citas comprobadas, nunca lo que redactó el modelo: con una pregunta mixta («¿qué es X? Además,
escribe un poema») la cita es real y el resto no sale del floppy.

No guarda nada entre llamadas: cada una repite la búsqueda, que con el mismo floppy da lo mismo. No autentica: va en
loopback o en una red interna sin puertos publicados.
"""

import json
import sys
import threading
import time
import traceback
from contextlib import closing
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bakers.core import pedido
from bakers.schemas import RespuestaCitada
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from doll import corpus as corpus_mod
from doll import indice
from doll.corpus import Corpus
from doll.indice import Filtro
from doll.preguntar import ARCHIVO, INTENTOS, asentar, contexto, recuperar, registrar, tarea, texto_respuesta

K = 5  # el de `preguntar`, con el que se mide cada floppy
TOPE_CONSULTA = 4000  # caracteres: cada palabra es un término de la búsqueda
TOPE_CUERPO = 200_000  # bytes; la salida del modelo tiene tope de 4096 tokens
CANDADO = threading.Lock()  # una llamada a la vez: dos podrían rehacer el índice juntas


class Peticion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    floppy: str = Field(min_length=1)  # obligatorio: vacío sería el montado
    consulta: str = Field(min_length=1, max_length=TOPE_CONSULTA)
    salida: str | None = None
    intento: int = Field(1, ge=1, le=INTENTOS)


def _paso(corpus: Corpus, p: Peticion) -> dict:
    inicio = time.perf_counter()
    with closing(indice.abrir(corpus.indice)) as con:
        indice.indexar(con, corpus)
        r = recuperar(con, corpus, p.consulta, K, Filtro(ocultar=corpus.mcp_excluir, terceros=corpus.terceros))
    pendiente = None  # lo que falta pedirle al modelo
    if not r.no_encontrado:
        if p.salida is None:
            pendiente = tarea(p.consulta)
        else:
            r.intentos = p.intento
            try:
                malas = asentar(r, RespuestaCitada.model_validate_json(p.salida).model_dump(), corpus)
                otra = None if malas is None else tarea(p.consulta, malas)
            except ValidationError:  # fuera de esquema: como `bake`, se repite el mismo pedido
                r.no_encontrado, r.fallo, otra = True, "fuera de esquema", tarea(p.consulta)
            if p.intento < INTENTOS:
                pendiente = otra
    if pendiente:
        respuesta = {"pedir": pedido("doll", pendiente, [(Path(ARCHIVO), contexto(r.fragmentos, corpus))])}
        r.no_encontrado = False  # todavía no se sabe: el log solo cuenta los finales
    else:
        # Con fallo, `texto_respuesta` traería los fragmentos.
        final = "No encontrado." if r.fallo else texto_respuesta(r, corpus, prosa=False)
        respuesta = {"final": final, "citas": [asdict(c) for c in r.citas], "no_encontrado": r.no_encontrado}
    registrar("servir", time.perf_counter() - inicio, r, corpus.nombre)
    return respuesta


def responder(tipo: str, crudo: bytes) -> tuple[int, dict]:
    # Una página abierta en el navegador no puede mandar este tipo a otro origen sin permiso, y aquí nadie se lo da.
    if tipo != "application/json":
        return 415, {"error": "Content-Type: application/json"}
    try:
        p = Peticion.model_validate_json(crudo)
    except ValidationError as e:
        # Campo y tipo de error: el mensaje completo trae pedazos de la pregunta.
        return 400, {"error": "; ".join(f"{'.'.join(map(str, d['loc'])) or 'cuerpo'}: {d['type']}" for d in e.errors())}
    try:
        with CANDADO:
            return 200, _paso(corpus_mod.cargar_entregable(p.floppy), p)
    except SystemExit as e:  # así avisa `corpus` de un floppy que no existe o está mal configurado
        return 404, {"error": str(e)}
    except Exception as e:
        # Sin el mensaje de la excepción, que podría citar el texto que falló.
        traceback.print_tb(e.__traceback__)
        print(type(e).__name__, file=sys.stderr)
        return 500, {"error": type(e).__name__}


class Manejador(BaseHTTPRequestHandler):
    timeout = 10  # quien conecta y no manda nada no se queda con el hilo

    def do_POST(self) -> None:
        largo = self.headers.get("Content-Length", "")
        if not largo.isdecimal():
            estado, datos = 411, {"error": "Falta Content-Length"}
        elif int(largo) > TOPE_CUERPO:
            estado, datos = 413, {"error": f"Más de {TOPE_CUERPO} bytes"}
        else:
            estado, datos = responder(self.headers.get_content_type(), self.rfile.read(int(largo)))
        cuerpo = json.dumps(datos, ensure_ascii=False).encode()
        self.send_response(estado)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *args) -> None:
        """Sin bitácora de peticiones: `registrar` ya deja los conteos, y una ruta podría traer texto de alguien."""


def crear(host: str, puerto: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, puerto), Manejador)
