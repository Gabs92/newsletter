#!/usr/bin/env python3
"""Genera el newsletter científico semanal.

Pasos:
  1. Descarga los feeds RSS de las revistas definidas en config.yaml.
  2. Se queda con los artículos publicados en los últimos N días.
  3. Si hay credenciales de Claude, le pide elegir los más relevantes y
     resumirlos en español; si no, ordena por palabras clave y usa el
     resumen original.
  4. Escribe el número en issues/AAAA-MM-DD.html y .md.
  5. Opcional: lo envía por email (variables SMTP_*).

Uso:
  python newsletter.py                # genera el número de esta semana
  python newsletter.py --sin-ia       # sin Claude (solo palabras clave)
  python newsletter.py --enviar       # además lo envía por email
"""

from __future__ import annotations

import argparse
import html
import os
import re
import smtplib
import ssl
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import feedparser
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, Field

RAIZ = Path(__file__).parent
USER_AGENT = "Mozilla/5.0 (compatible; weekly-science-digest/1.0)"
MAX_CARACTERES_RESUMEN = 1200


# ---------------------------------------------------------------------------
# Modelos de datos
# ---------------------------------------------------------------------------

@dataclass
class Articulo:
    id: str
    titulo: str
    enlace: str
    revista: str
    fecha: datetime | None
    resumen_original: str
    # Rellenados después de la selección:
    titulo_es: str = ""
    resumen_es: str = ""
    por_que_importa: str = ""
    puntuacion: float = 0.0


@dataclass
class Seccion:
    nombre: str
    emoji: str
    articulos: list[Articulo] = field(default_factory=list)


# Esquema de la respuesta estructurada que pedimos a Claude
class ArticuloElegido(BaseModel):
    id: str = Field(description="El id exacto del artículo candidato, p. ej. 'A12'")
    titulo_es: str = Field(description="Título traducido al español, claro y atractivo")
    resumen_es: str = Field(description="Resumen en español de 2-3 frases, sin jerga innecesaria")
    por_que_importa: str = Field(description="Una frase sobre por qué este hallazgo es relevante")


class SeleccionTema(BaseModel):
    articulos: list[ArticuloElegido]


class Editorial(BaseModel):
    introduccion: str = Field(description="Párrafo de apertura (3-4 frases) que conecte lo más destacado de la semana")


# ---------------------------------------------------------------------------
# 1-2. Descarga y filtrado
# ---------------------------------------------------------------------------

def limpiar_html(texto: str) -> str:
    texto = re.sub(r"<[^>]+>", " ", texto or "")
    texto = html.unescape(texto)
    return re.sub(r"\s+", " ", texto).strip()


def fecha_de(entrada) -> datetime | None:
    for clave in ("published_parsed", "updated_parsed", "created_parsed"):
        valor = entrada.get(clave)
        if valor:
            return datetime(*valor[:6], tzinfo=timezone.utc)
    return None


# Entradas que no son investigación (editoriales, correcciones, etc.)
NO_INVESTIGACION = re.compile(
    r"^(correction|erratum|author correction|publisher correction|retraction|editorial|"
    r"in this issue|this week|news|daily briefing|a thank you to our|reviewer acknowledg)",
    re.IGNORECASE,
)


def descargar_feed(nombre: str, url: str, desde: datetime, max_items: int | None) -> list[Articulo]:
    datos = feedparser.parse(url, agent=USER_AGENT)
    if datos.bozo and not datos.entries:
        print(f"  ⚠️  {nombre}: no se pudo leer el feed ({datos.get('bozo_exception')})", file=sys.stderr)
        return []

    articulos = []
    for entrada in datos.entries[: max_items or None]:
        fecha = fecha_de(entrada)
        # Algunos feeds (p. ej. tablas de contenido) no traen fecha: los aceptamos.
        if fecha and fecha < desde:
            continue
        titulo = limpiar_html(entrada.get("title", ""))
        enlace = entrada.get("link", "")
        if not titulo or not enlace or NO_INVESTIGACION.match(titulo):
            continue
        resumen = limpiar_html(entrada.get("summary") or entrada.get("description") or "")
        articulos.append(Articulo(
            id="",
            titulo=titulo,
            enlace=enlace,
            revista=nombre,
            fecha=fecha,
            resumen_original=resumen[:MAX_CARACTERES_RESUMEN],
        ))
    print(f"  · {nombre}: {len(articulos)} artículos recientes")
    return articulos


def recolectar(config: dict) -> dict[str, list[Articulo]]:
    desde = datetime.now(timezone.utc) - timedelta(days=config.get("dias", 7))
    por_tema: dict[str, list[Articulo]] = {}
    vistos: set[str] = set()
    contador = 0

    for tema in config["temas"]:
        print(f"{tema.get('emoji', '')} {tema['nombre']}")
        candidatos = []
        for feed in tema["feeds"]:
            for art in descargar_feed(feed["nombre"], feed["url"], desde, feed.get("max_items")):
                clave = art.enlace.split("?")[0].lower()
                if clave in vistos:
                    continue
                vistos.add(clave)
                contador += 1
                art.id = f"A{contador}"
                candidatos.append(art)
        por_tema[tema["nombre"]] = candidatos
    return por_tema


# ---------------------------------------------------------------------------
# 3a. Selección sin IA (palabras clave)
# ---------------------------------------------------------------------------

def seleccionar_por_palabras_clave(tema: dict, candidatos: list[Articulo], n: int) -> list[Articulo]:
    claves = [p.lower() for p in tema.get("palabras_clave", [])]
    utiles = list(candidatos)
    for art in utiles:
        texto = f"{art.titulo} {art.resumen_original}".lower()
        art.puntuacion = sum(texto.count(c) for c in claves) + (1 if art.resumen_original else 0)
        art.titulo_es = art.titulo
        art.resumen_es = art.resumen_original[:400] + ("…" if len(art.resumen_original) > 400 else "")
    utiles.sort(key=lambda a: (a.puntuacion, a.fecha or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return utiles[:n]


# ---------------------------------------------------------------------------
# 3b. Selección y resumen con Claude
# ---------------------------------------------------------------------------

SISTEMA = """Eres el editor de un newsletter científico semanal escrito en {idioma}.
Tu lector es una persona curiosa y bien informada, pero no especialista.

Intereses del lector:
{intereses}

Cuando elijas artículos:
- Prioriza investigación original con hallazgos novedosos o impacto práctico.
- Descarta correcciones, erratas, editoriales, notas de prensa repetidas y
  artículos cuyo título y resumen no den información suficiente.
- Evita elegir dos artículos sobre el mismo hallazgo.
- No inventes datos: resume solo lo que aparece en el título y el resumen.
  Si el resumen es escueto, sé prudente en lo que afirmas."""


def crear_cliente():
    import anthropic
    return anthropic.Anthropic()


def llamar_claude(cliente, config: dict, prompt: str, esquema):
    """Pide a Claude una respuesta validada contra `esquema` (pydantic)."""
    respuesta = cliente.beta.messages.parse(
        model=config.get("modelo", "claude-opus-5-5"),
        max_tokens=16000,
        system=SISTEMA.format(idioma=config.get("idioma", "español"), intereses=config.get("intereses", "")),
        thinking={"type": "adaptive"},
        output_config={"effort": "medium"},
        # Si el modelo rechazara la petición, el servidor la reintenta con otro modelo.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": prompt}],
        output_format=esquema,
    )
    if respuesta.stop_reason == "refusal":
        raise RuntimeError("Claude rechazó la petición")
    if respuesta.stop_reason == "max_tokens":
        raise RuntimeError("La respuesta de Claude se cortó (max_tokens)")
    return respuesta.parsed_output


def seleccionar_con_claude(cliente, config: dict, tema: dict, candidatos: list[Articulo], n: int) -> list[Articulo]:
    if not candidatos:
        return []
    lista = "\n\n".join(
        f"[{a.id}] {a.titulo}\nRevista: {a.revista}\nResumen: {a.resumen_original or '(sin resumen)'}"
        for a in candidatos
    )
    prompt = (
        f"Estos son los artículos publicados esta semana en el tema «{tema['nombre']}».\n"
        f"Elige los {n} más relevantes e interesantes para el lector (o menos, si no hay "
        f"suficientes que valgan la pena) y ordénalos del más al menos destacado.\n\n"
        f"<candidatos>\n{lista}\n</candidatos>"
    )
    seleccion: SeleccionTema = llamar_claude(cliente, config, prompt, SeleccionTema)

    por_id = {a.id: a for a in candidatos}
    elegidos = []
    for e in seleccion.articulos[:n]:
        art = por_id.get(e.id.strip("[] "))
        if art is None or art in elegidos:
            continue  # id inexistente o repetido: lo ignoramos
        art.titulo_es, art.resumen_es, art.por_que_importa = e.titulo_es, e.resumen_es, e.por_que_importa
        elegidos.append(art)
    return elegidos


def escribir_introduccion(cliente, config: dict, secciones: list[Seccion]) -> str:
    destacados = "\n".join(
        f"- [{s.nombre}] {a.titulo_es}: {a.resumen_es}" for s in secciones for a in s.articulos
    )
    prompt = (
        "Escribe la introducción del número de esta semana a partir de los artículos "
        f"seleccionados. Tono cercano y entusiasta, sin exagerar.\n\n{destacados}"
    )
    editorial: Editorial = llamar_claude(cliente, config, prompt, Editorial)
    return editorial.introduccion


# ---------------------------------------------------------------------------
# 4. Renderizado
# ---------------------------------------------------------------------------

def renderizar(config: dict, secciones: list[Seccion], introduccion: str, fecha: datetime) -> tuple[str, str]:
    entorno = Environment(
        loader=FileSystemLoader(RAIZ / "templates"),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    inicio = fecha - timedelta(days=config.get("dias", 7))
    contexto = dict(
        titulo=config.get("titulo", "Newsletter científico"),
        descripcion=config.get("descripcion", ""),
        introduccion=introduccion,
        secciones=[s for s in secciones if s.articulos],
        rango=f"{inicio:%d/%m/%Y} – {fecha:%d/%m/%Y}",
        fuentes=sorted({f["nombre"] for t in config["temas"] for f in t["feeds"]}),
    )
    return (
        entorno.get_template("newsletter.html.j2").render(**contexto),
        entorno.get_template("newsletter.md.j2").render(**contexto),
    )


# ---------------------------------------------------------------------------
# 5. Envío por email
# ---------------------------------------------------------------------------

def enviar_email(asunto: str, cuerpo_html: str, cuerpo_texto: str) -> None:
    requeridas = ["SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO"]
    faltan = [v for v in requeridas if not os.environ.get(v)]
    if faltan:
        raise SystemExit(f"Para enviar por email faltan las variables: {', '.join(faltan)}")

    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = os.environ.get("EMAIL_FROM", os.environ["SMTP_USER"])
    destinatarios = [d.strip() for d in os.environ["EMAIL_TO"].split(",") if d.strip()]
    msg["To"] = msg["From"]
    msg["Bcc"] = ", ".join(destinatarios)  # en copia oculta, para no exponer direcciones
    msg.set_content(cuerpo_texto)
    msg.add_alternative(cuerpo_html, subtype="html")

    puerto = int(os.environ.get("SMTP_PORT", "465"))
    contexto = ssl.create_default_context()
    if puerto == 465:
        with smtplib.SMTP_SSL(os.environ["SMTP_HOST"], puerto, context=contexto) as s:
            s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            s.send_message(msg)
    else:
        with smtplib.SMTP(os.environ["SMTP_HOST"], puerto) as s:
            s.starttls(context=contexto)
            s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            s.send_message(msg)
    print(f"📧 Enviado a {len(destinatarios)} destinatario(s)")


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=RAIZ / "config.yaml", type=Path)
    parser.add_argument("--sin-ia", action="store_true", help="No usar Claude; ordenar por palabras clave")
    parser.add_argument("--enviar", action="store_true", help="Enviar por email al terminar")
    parser.add_argument("--salida", default=RAIZ / "issues", type=Path)
    args = parser.parse_args()

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    n = config.get("articulos_por_tema", 4)
    hoy = datetime.now(timezone.utc)

    print("📡 Descargando feeds…")
    por_tema = recolectar(config)

    cliente = None
    if not args.sin_ia:
        try:
            cliente = crear_cliente()
        except Exception as e:  # sin credenciales u otro problema de configuración
            print(f"⚠️  No se pudo iniciar Claude ({e}); uso selección por palabras clave.", file=sys.stderr)

    secciones = []
    for tema in config["temas"]:
        candidatos = por_tema[tema["nombre"]]
        elegidos = []
        if cliente:
            print(f"🤖 Claude seleccionando «{tema['nombre']}» entre {len(candidatos)} candidatos…")
            try:
                elegidos = seleccionar_con_claude(cliente, config, tema, candidatos, n)
            except Exception as e:
                print(f"⚠️  Falló la selección con Claude ({e}); uso palabras clave.", file=sys.stderr)
        if not elegidos:
            elegidos = seleccionar_por_palabras_clave(tema, candidatos, n)
        secciones.append(Seccion(tema["nombre"], tema.get("emoji", ""), elegidos))

    introduccion = config.get("descripcion", "")
    if cliente and any(s.articulos for s in secciones):
        try:
            introduccion = escribir_introduccion(cliente, config, secciones)
        except Exception as e:
            print(f"⚠️  No se pudo escribir la introducción ({e}).", file=sys.stderr)

    cuerpo_html, cuerpo_md = renderizar(config, secciones, introduccion, hoy)
    args.salida.mkdir(parents=True, exist_ok=True)
    base = args.salida / f"{hoy:%Y-%m-%d}"
    base.with_suffix(".html").write_text(cuerpo_html, encoding="utf-8")
    base.with_suffix(".md").write_text(cuerpo_md, encoding="utf-8")
    total = sum(len(s.articulos) for s in secciones)
    print(f"✅ Número generado con {total} artículos: {base}.html / .md")

    if args.enviar:
        enviar_email(f"{config.get('titulo')} · {hoy:%d/%m/%Y}", cuerpo_html, cuerpo_md)


if __name__ == "__main__":
    main()
