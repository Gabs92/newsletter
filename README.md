# Radar Científico Semanal 🔬💻🌱

Un newsletter semanal y automático con lo más relevante en **tecnología, ciencia y agricultura**,
sacado directamente de revistas científicas (Nature, Science, PNAS, Cell, Nature Food,
Nature Plants, Frontiers in Plant Science, arXiv…) y resumido en español por Claude.

## Cómo funciona

1. **Recolecta**: descarga los feeds RSS de las revistas de `config.yaml` y se queda con lo publicado en los últimos 7 días.
2. **Selecciona y resume**: Claude lee los títulos y resúmenes de cada tema, elige los más relevantes según *tus intereses*, y escribe para cada uno un título en español, un resumen breve y un «por qué importa». También redacta la introducción del número.
3. **Publica**: genera `issues/AAAA-MM-DD.html` (listo para email) y `issues/AAAA-MM-DD.md`.
4. **Envía** (opcional): lo manda por email vía SMTP.

Si no hay credenciales de Claude, funciona igual pero ordena por palabras clave y muestra el resumen original en inglés.

## Uso local

```bash
pip install -r requirements.txt
```

```bash
export ANTHROPIC_API_KEY=sk-ant-...   # tu clave de https://console.anthropic.com
```

```bash
python newsletter.py
```

Opciones: `--sin-ia` (sin Claude), `--enviar` (envía por email), `--config otro.yaml`.

## Personalizarlo

Todo está en `config.yaml`:

- **`intereses`**: describe con tus palabras lo que te interesa; es lo que más influye en la selección.
- **`temas`**: añade o quita temas y revistas. Casi todas las revistas tienen RSS
  (Nature: `https://www.nature.com/<revista>.rss`; Science/PNAS: enlace «RSS» en su web; arXiv: `https://rss.arxiv.org/rss/<categoría>`).
- **`articulos_por_tema`**, **`dias`**, **`modelo`**.

## Automatizarlo cada semana (GitHub Actions)

El workflow `.github/workflows/newsletter.yml` se ejecuta cada lunes, guarda el número en `issues/` y, si configuraste el email, lo envía.

En GitHub → *Settings → Secrets and variables → Actions*, añade:

| Secreto | Para qué |
|---|---|
| `ANTHROPIC_API_KEY` | Resúmenes con Claude |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | Envío por email (con Gmail: `smtp.gmail.com`, `465`, tu correo y una [contraseña de aplicación](https://myaccount.google.com/apppasswords)) |
| `EMAIL_TO` | Destinatarios separados por comas (van en copia oculta) |

También puedes lanzarlo a mano desde la pestaña **Actions → Newsletter semanal → Run workflow**.

## Coste aproximado

Cada número hace 4 llamadas a Claude con unos 200 títulos y resúmenes (~60–80 mil tokens de entrada): alrededor de 0,30–0,60 USD por semana con Claude Opus 5.5. Para abaratarlo, cambia `modelo` a `claude-sonnet-5-5` o reduce `max_items` en los feeds grandes.
