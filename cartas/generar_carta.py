#!/home/bartu/.venvs/docx/bin/python
"""Genera la carta de presentación para una oferta concreta del CSV de Airbus.

Rellena la plantilla ({{POSICION}}, {{FRASE_ENC_ES}}, {{FRASE_ENC_EN}}) con el
título oficial de la oferta y su frase de encaje, y exporta DOCX + PDF.

Uso:
    generar_carta.py JR10389233          # una oferta concreta
    generar_carta.py --pendientes        # todas las del CSV sin enviar
    generar_carta.py --todas             # todas las del CSV
    generar_carta.py --borradores        # las que tengan borrador sin revisar
    generar_carta.py JR10389233 --sin-pdf

Dos orígenes de frase de encaje, y no se mezclan:
  - frases_por_oferta.json      -> revisadas por Bartu -> cartas en generadas/
  - borradores_por_oferta.json  -> redactadas sin revisar (por el cron) -> borradores/
Si un ID está en los dos sitios, gana la revisada.

Requiere: python-docx (en el venv) y LibreOffice para el PDF. Si a una oferta no
le corresponde ninguna frase, ese ID se salta con aviso: nunca se genera una
carta a medias ni con texto de relleno.
"""

import csv
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

from docx import Document

AQUI = Path(__file__).resolve().parent
PLANTILLA = AQUI.parent / "Gonzalo Bartual Cover Letter.docx"
FRASES = AQUI / "frases_por_oferta.json"            # frases revisadas por Bartu
BORRADORES = AQUI / "borradores_por_oferta.json"    # redactadas por el cron, sin revisar
CSV_OFERTAS = Path("/home/bartu/Documents/airbus-ofertas/ofertas_airbus.csv")
SALIDA = AQUI / "generadas"          # cartas con frase revisada
SALIDA_BORRADORES = AQUI / "borradores"   # cartas con frase sin revisar
SOFFICE = "/usr/bin/soffice"

TOKENS = ("POSICION", "FRASE_ENC_ES", "FRASE_ENC_EN")

# Etiquetas de género que Airbus añade al título y que no deben ir en la carta.
ETIQUETA_GENERO = re.compile(
    r"\s*\(\s*(?:[mfdwh]\s*/\s*){1,3}[mfdwh]\s*\)\s*$"
    r"|\s*\(\s*all\s+genders?\s*\)\s*$",
    re.I,
)
PREFIJO_CAMPUS = re.compile(r"^\s*#\s*(?:core\s+)?digital\s*campus\s*[-–—]?\s*", re.I)


def limpiar_titulo(titulo):
    """Título tal y como debe aparecer en la carta."""
    limpio = PREFIJO_CAMPUS.sub("", titulo or "").strip()
    anterior = None
    while anterior != limpio:          # puede haber varias etiquetas seguidas
        anterior = limpio
        limpio = ETIQUETA_GENERO.sub("", limpio).strip()
    return re.sub(r"\s{2,}", " ", limpio)


def slug(texto, limite=70):
    sin_acentos = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    limpio = re.sub(r"[^A-Za-z0-9]+", "-", sin_acentos).strip("-")
    return limpio[:limite].rstrip("-")


def _localizar(p, token):
    """Posición del token dentro del párrafo, aunque esté partido entre runs."""
    pos = p.text.find(token)
    if pos < 0:
        return None
    fin = pos + len(token)
    indice, inicio, cierre = 0, None, None
    for k, run in enumerate(p.runs):
        largo = len(run.text)
        if inicio is None and indice <= pos < indice + largo:
            inicio = (k, pos - indice)
        if indice < fin <= indice + largo:
            cierre = (k, fin - indice)
            break
        indice += largo
    if inicio is None or cierre is None:
        return None
    return inicio, cierre


def rellenar_parrafo(parrafo, valores):
    """Sustituye los tokens conservando el formato de cada run.

    Word trocea el texto en runs, así que un token puede estar repartido entre
    varios. Si cabe en un run, se reemplaza ahí (formato intacto, importante
    porque el nombre del puesto va en negrita). Si no, se colapsa solo el tramo
    afectado y se vacían los runs intermedios.
    """
    cambiado = False
    for token, valor in valores.items():
        marca = "{{" + token + "}}"
        if marca not in parrafo.text:
            continue
        for run in parrafo.runs:
            if marca in run.text:
                run.text = run.text.replace(marca, valor)
                cambiado = True
                break
        else:
            localizado = _localizar(parrafo, marca)
            if not localizado:
                continue
            (i, off_i), (j, off_j) = localizado
            runs = parrafo.runs
            sufijo = runs[j].text[off_j:] if j != i else ""
            runs[i].text = runs[i].text[:off_i] + valor + sufijo
            for k in range(i + 1, j + 1):
                runs[k]._r.getparent().remove(runs[k]._r)
            cambiado = True
    return cambiado


def cargar_json(ruta):
    """Lee un JSON de frases ignorando las claves de comentario (_nota, ...)."""
    if not ruta.exists():
        return {}
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    return {k: v for k, v in datos.items() if not k.startswith("_")}


def leer_ofertas():
    if not CSV_OFERTAS.exists():
        sys.exit(f"No encuentro el CSV de ofertas: {CSV_OFERTAS}")
    with CSV_OFERTAS.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def elegir_frase(ident, revisadas, borradores, solo_borradores=False):
    """Devuelve (frase, carpeta_destino, estado). Revisada siempre gana al borrador."""
    if not solo_borradores and ident in revisadas:
        return revisadas[ident], SALIDA, "revisada"
    if ident in borradores:
        return borradores[ident], SALIDA_BORRADORES, "BORRADOR"
    return None, None, None


def generar(oferta, revisadas, borradores, con_pdf=True, solo_borradores=False):
    ident = oferta["id_oferta"]
    frase, destino_dir, estado = elegir_frase(ident, revisadas, borradores, solo_borradores)
    if not frase or destino_dir is None:
        print(f"  AVISO: sin frase de encaje para {ident} "
              f"({oferta['titulo'][:60]}); se salta. Añádela a {FRASES.name} "
              f"o a {BORRADORES.name}.")
        return None

    posicion = limpiar_titulo(oferta["titulo"])
    valores = {
        "POSICION": posicion,
        "FRASE_ENC_ES": frase["es"],
        "FRASE_ENC_EN": frase["en"],
    }

    destino_dir.mkdir(parents=True, exist_ok=True)
    doc = Document(PLANTILLA)
    pendientes = list(TOKENS)
    for parrafo in doc.paragraphs:
        if "{{" not in parrafo.text:
            continue
        rellenar_parrafo(parrafo, valores)
        pendientes = [t for t in pendientes if "{{" + t + "}}" not in parrafo.text]

    # Ningún token puede sobrevivir: si queda alguno, la carta saldría a medias.
    restantes = [t for t in TOKENS
                 if any("{{" + t + "}}" in p.text for p in doc.paragraphs)]
    if restantes:
        print(f"  ERROR: quedan tokens sin rellenar en {ident}: {restantes}. No se guarda.")
        return None

    destino = destino_dir / f"{ident}_{slug(posicion)}.docx"
    doc.save(destino)
    print(f"  [{estado}] DOCX: {destino}")

    if not con_pdf:
        return destino

    if not Path(SOFFICE).exists():
        print("  AVISO: LibreOffice no está disponible; se omite el PDF.")
        return destino

    # Perfil de usuario propio: si Bartu tiene LibreOffice abierto, una
    # conversión headless sin perfil aislado falla.
    perfil = "file:///tmp/lo_carta_profile"
    resultado = subprocess.run(
        [SOFFICE, "--headless", f"-env:UserInstallation={perfil}",
         "--convert-to", "pdf", "--outdir", str(destino_dir), str(destino)],
        capture_output=True, text=True, timeout=180,
    )
    pdf = destino.with_suffix(".pdf")
    if pdf.exists():
        print(f"  [{estado}] PDF:  {pdf}")
    else:
        print(f"  ERROR al convertir a PDF: {resultado.stdout.strip()} {resultado.stderr.strip()}")
    return destino


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 1
    con_pdf = "--sin-pdf" not in args
    revisadas = cargar_json(FRASES)
    borradores = cargar_json(BORRADORES)
    ofertas = leer_ofertas()
    por_id = {o["id_oferta"]: o for o in ofertas}

    if "--borradores" in args:
        candidatas = [por_id[i] for i in sorted(borradores) if i in por_id]
        if not candidatas:
            print(f"No hay borradores que generar en {BORRADORES.name}.")
            return 0
        print(f"Generando {len(candidatas)} carta(s) en BORRADOR (pendientes de revisión)...")
        hechas = sum(1 for o in candidatas
                     if generar(o, revisadas, borradores, con_pdf, solo_borradores=True))
        print(f"\nGeneradas {hechas} de {len(candidatas)}. Carpeta: {SALIDA_BORRADORES}")
        return 0

    if "--todas" in args or "--pendientes" in args:
        candidatas = ofertas
        if "--pendientes" in args:
            candidatas = [o for o in ofertas
                          if o.get("estado_envio", "").lower() not in ("enviada", "descartada")]
        if not candidatas:
            print("No hay ofertas que generar.")
            return 0
        print(f"Generando {len(candidatas)} carta(s)...")
        hechas = sum(1 for o in candidatas if generar(o, revisadas, borradores, con_pdf))
        print(f"\nGeneradas {hechas} de {len(candidatas)}. "
              f"Revisadas: {SALIDA} | Borradores: {SALIDA_BORRADORES}")
        return 0

    hechas = 0
    for ident in args:
        if ident.startswith("--"):
            continue
        oferta = por_id.get(ident)
        if not oferta:
            print(f"No encuentro la oferta {ident} en {CSV_OFERTAS}")
            continue
        print(f"Oferta {ident}: {limpiar_titulo(oferta['titulo'])}")
        if generar(oferta, revisadas, borradores, con_pdf):
            hechas += 1
    return 0 if hechas else 1


if __name__ == "__main__":
    sys.exit(main())
