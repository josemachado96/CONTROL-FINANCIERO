import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import unicodedata
from datetime import date, datetime
from zoneinfo import ZoneInfo

from jinja2 import Template
import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
import streamlit as st
import streamlit.components.v1 as components

try:
    from google import genai
    from google.genai import types
except Exception:
    genai = None
    types = None

try:
    import firebase_admin
    from firebase_admin import credentials, firestore
except Exception:
    firebase_admin = None
    credentials = None
    firestore = None

st.set_page_config(
    page_title="FinanzaPro — Control Financiero con Capu 🐱",
    page_icon="🐱",
    layout="wide",
    initial_sidebar_state="collapsed",
)

ZONA_LOCAL = ZoneInfo("America/Guayaquil")
ARCH_USUARIOS = "usuarios_db.json"
MODELO_GEMINI = "gemini-2.5-flash-lite"


def hoy_local() -> date:
    return datetime.now(ZONA_LOCAL).date()


def ahora_local_str() -> str:
    return datetime.now(ZONA_LOCAL).strftime("%Y-%m-%d %H:%M")


def normalizar_texto(texto: str) -> str:
    if not texto:
        return ""
    limpio = unicodedata.normalize("NFD", str(texto).lower().strip())
    limpio = "".join(c for c in limpio if unicodedata.category(c) != "Mn")
    return " ".join(limpio.split())


def nombre_hoja_excel(nombre: str, usados: set) -> str:
    limpio = re.sub(r'[\\/*?:]', "", str(nombre)).strip() or "Hoja"
    limpio = limpio.replace(" ", "_")[:28]
    candidato = limpio
    contador = 2
    while candidato.lower() in usados:
        sufijo = f"_{contador}"
        candidato = f"{limpio[:31 - len(sufijo)]}{sufijo}"
        contador += 1
    usados.add(candidato.lower())
    return candidato


def sumar_meses(anio: int, mes: int, delta_meses: int) -> tuple[int, int]:
    total_m = (anio * 12 + (mes - 1)) + delta_meses
    nuevo_anio = total_m // 12
    nuevo_mes = (total_m % 12) + 1
    return nuevo_anio, nuevo_mes


def tarjetas_por_defecto():
    return [
        {
            "nombre": "Diners Club",
            "dia_corte": 19,
            "dia_pago": 10,
            "maximo_pagar": 500.0,
        },
        {
            "nombre": "Pacificard",
            "dia_corte": 24,
            "dia_pago": 15,
            "maximo_pagar": 400.0,
        },
    ]


def obtener_api_key_gemini() -> str:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        try:
            if "GEMINI_API_KEY" in st.secrets:
                api_key = str(st.secrets["GEMINI_API_KEY"]).strip()
        except Exception:
            pass
    return api_key


def buscar_archivo_existente(rutas):
    for ruta in rutas:
        if os.path.exists(ruta):
            return ruta
    return None


def archivo_a_data_uri(ruta):
    if not ruta or not os.path.exists(ruta):
        return ""
    ext = os.path.splitext(ruta)[1].lower()
    if ext == ".wav":
        mime = "audio/wav"
    elif ext == ".m4a":
        mime = "audio/mp4"
    elif ext == ".gif":
        mime = "image/gif"
    elif ext in (".jpg", ".jpeg"):
        mime = "image/jpeg"
    elif ext == ".png":
        mime = "image/png"
    else:
        mime = "audio/mpeg"

    with open(ruta, "rb") as f:
        return f"data:{mime};base64," + base64.b64encode(f.read()).decode("utf-8")


# ---------------------------------------------------------
# FONDO DE INICIO (CAPU) + PWA PARA MÓVIL
# ---------------------------------------------------------
FONDO_CAPU_RUTAS = [
    "fondo inicio.jpg",
    "fondo_inicio.jpg",
    "assets/fondo inicio.jpg",
    "assets/fondo_inicio.jpg",
]


def cargar_fondo_capu_b64() -> str:
    ruta = buscar_archivo_existente(FONDO_CAPU_RUTAS)
    if not ruta:
        return ""
    with open(ruta, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def mostrar_hero_capu(usuario_nombre: str = "Invitado", mes_txt: str = "", anio_txt: str = ""):
    fondo_b64 = cargar_fondo_capu_b64()
    sub_periodo = f" · {mes_txt} {anio_txt}".strip(" ·")

    img_html = (
        f'<img src="data:image/jpeg;base64,{fondo_b64}" alt="Capuchino en el jardín" '
        f'style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:center;" />'
        if fondo_b64
        else '<div style="position:absolute;inset:0;background:linear-gradient(135deg,#0f172a 0%,#1e3a8a 55%,#78350f 100%);"></div>'
    )

    html_hero = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8" />
      <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
        .hero-wrap {{
          position: relative;
          min-height: 440px;
          width: 100%;
          border-radius: 18px;
          overflow: hidden;
          border: 1px solid rgba(251, 191, 36, 0.35);
          box-shadow: 0 14px 34px rgba(15, 23, 42, 0.22);
          display: flex;
          flex-direction: column;
          justify-content: space-between;
          color: #ffffff;
        }}
        .hero-overlay {{
          position: absolute;
          inset: 0;
          background: linear-gradient(180deg, rgba(2, 6, 23, 0.68) 0%, rgba(2, 6, 23, 0.45) 50%, rgba(2, 6, 23, 0.78) 100%);
        }}
        .hero-nav {{
          position: relative;
          z-index: 2;
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          padding: 16px 24px;
          font-size: 13px;
        }}
        .brand {{
          display: flex;
          align-items: center;
          gap: 8px;
          font-weight: 700;
          font-size: 15px;
          letter-spacing: -0.01em;
        }}
        .nav-links {{
          display: flex;
          flex-wrap: wrap;
          gap: 16px;
          color: rgba(255, 255, 255, 0.85);
        }}
        .nav-links span {{
          background: rgba(255, 255, 255, 0.1);
          padding: 5px 11px;
          border-radius: 999px;
          font-size: 12px;
          border: 1px solid rgba(255, 255, 255, 0.16);
        }}
        .user-pill {{
          background: rgba(37, 99, 235, 0.85);
          padding: 6px 14px;
          border-radius: 999px;
          font-weight: 600;
          font-size: 12px;
        }}
        .hero-body {{
          position: relative;
          z-index: 2;
          max-width: 700px;
          margin: auto;
          padding: 28px 24px 40px 24px;
          text-align: center;
        }}
        .hero-kicker {{
          display: inline-block;
          font-size: 12px;
          font-weight: 600;
          background: rgba(245, 158, 11, 0.24);
          border: 1px solid rgba(251, 191, 36, 0.55);
          color: #fde68a;
          padding: 4px 12px;
          border-radius: 999px;
          margin-bottom: 12px;
        }}
        .hero-title {{
          font-size: clamp(28px, 4.4vw, 46px);
          font-weight: 800;
          line-height: 1.12;
          letter-spacing: -0.02em;
          text-shadow: 0 2px 14px rgba(0, 0, 0, 0.45);
        }}
        .hero-desc {{
          margin-top: 12px;
          font-size: clamp(14px, 1.8vw, 16px);
          line-height: 1.5;
          color: rgba(255, 255, 255, 0.92);
        }}
        .hero-actions {{
          margin-top: 22px;
          display: flex;
          flex-wrap: wrap;
          justify-content: center;
          gap: 10px;
        }}
        .btn-primary {{
          background: #2563eb;
          color: #fff;
          padding: 10px 18px;
          border-radius: 10px;
          font-size: 13px;
          font-weight: 600;
          box-shadow: 0 6px 16px rgba(37, 99, 235, 0.45);
        }}
        .btn-secondary {{
          background: rgba(15, 23, 42, 0.72);
          color: #fff;
          padding: 10px 18px;
          border-radius: 10px;
          font-size: 13px;
          font-weight: 600;
          border: 1px solid rgba(255, 255, 255, 0.25);
        }}
      </style>
    </head>
    <body>
      <div class="hero-wrap">
        {img_html}
        <div class="hero-overlay"></div>

        <div class="hero-nav">
          <div class="brand">
            <span>🐱</span>
            <span>Capuchino Finanzas</span>
          </div>
          <div class="nav-links">
            <span>Presupuesto & Ahorro</span>
            <span>IVA 15% & SOLCA</span>
            <span>Tarjetas & Cuotas</span>
            <span>Préstamos</span>
          </div>
          <div class="user-pill">{usuario_nombre}{f" · {sub_periodo}" if sub_periodo else ""}</div>
        </div>

        <div class="hero-body">
          <div class="hero-kicker">✨ Asistente financiero con Capu</div>
          <h1 class="hero-title">Control financiero con Capu</h1>
          <p class="hero-desc">
            Organiza tus ingresos, tope mensual y quincenal, metas de ahorro, cuotas diferidas,
            impuestos (IVA 15% y SOLCA 0.5%) y préstamos en un solo lugar.
          </p>
          <div class="hero-actions">
            <span class="btn-primary">Panel & Tarjetas</span>
            <span class="btn-secondary">Dictado por voz y consulta con Capu</span>
          </div>
        </div>
      </div>
    </body>
    </html>
    """
    components.html(html_hero, height=455, scrolling=False)


def inyectar_pwa_en_padre(titulo_app: str = "FinanzaPro — Capu", color_tema: str = "#d97706"):
    icono_uri = ""
    for ruta in [
        "capu_normal.jpeg",
        "assets/capu_normal.jpeg",
        "capu_hablando.jpeg",
        "assets/capu_hablando.jpeg",
        "capu_alerta.jpeg",
        "assets/capu_alerta.jpeg",
    ]:
        if os.path.exists(ruta):
            ext = os.path.splitext(ruta)[1].lower()
            mime = "image/png" if ext == ".png" else "image/jpeg"
            with open(ruta, "rb") as f:
                icono_uri = f"data:{mime};base64," + base64.b64encode(f.read()).decode("utf-8")
            break

    manifest_obj = {
        "name": titulo_app,
        "short_name": "Capu Finanzas",
        "start_url": ".",
        "display": "standalone",
        "background_color": "#fffbeb",
        "theme_color": color_tema,
        "icons": ([{"src": icono_uri, "sizes": "192x192", "type": "image/jpeg"}] if icono_uri else []),
    }

    html_pwa = f"""
    <script>
        (function() {{
            const parentDoc = window.parent ? window.parent.document : document;
            const head = parentDoc.head;
            if (!head) return;

            function asegurarMeta(name, content) {{
                let el = head.querySelector(`meta[name="${{name}}"]`);
                if (!el) {{
                    el = parentDoc.createElement("meta");
                    el.setAttribute("name", name);
                    head.appendChild(el);
                }}
                el.setAttribute("content", content);
            }}

            asegurarMeta("apple-mobile-web-app-capable", "yes");
            asegurarMeta("mobile-web-app-capable", "yes");
            asegurarMeta("apple-mobile-web-app-status-bar-style", "default");
            asegurarMeta("apple-mobile-web-app-title", {json.dumps(titulo_app)});
            asegurarMeta("theme-color", {json.dumps(color_tema)});

            const iconoSrc = {json.dumps(icono_uri)};
            if (iconoSrc) {{
                let touchIcon = head.querySelector('link[rel="apple-touch-icon"]');
                if (!touchIcon) {{
                    touchIcon = parentDoc.createElement("link");
                    touchIcon.setAttribute("rel", "apple-touch-icon");
                    head.appendChild(touchIcon);
                }}
                touchIcon.setAttribute("href", iconoSrc);
            }}

            const manifestBlob = new Blob([{json.dumps(manifest_obj)}], {{ type: "application/json" }});
            const manifestUrl = URL.createObjectURL(manifestBlob);
            let linkManifest = head.querySelector('link[rel="manifest"]');
            if (!linkManifest) {{
                linkManifest = parentDoc.createElement("link");
                linkManifest.setAttribute("rel", "manifest");
                head.appendChild(linkManifest);
            }}
            linkManifest.setAttribute("href", manifestUrl);
        }})();
    </script>
    """
    components.html(html_pwa, height=0)


inyectar_pwa_en_padre("FinanzaPro — Capu", "#d97706")


# ---------------------------------------------------------
# IMÁGENES, GESTOS Y VOZ DE CAPUCHINO
# ---------------------------------------------------------
ESTADOS_CAPUCHINO = {
    "caminando": ["capu_caminando.gif", "capu_normal.jpeg", "assets/capu_normal.jpeg"],
    "hablando": ["capu_hablando.gif", "capu_hablando.jpeg", "assets/capu_hablando.jpeg"],
    "curioso": ["capu_curioso.gif", "capu_normal.jpeg", "assets/capu_normal.jpeg"],
    "molesto": ["capu_molesto.gif", "capu_alerta.jpeg", "assets/capu_alerta.jpeg"],
    "normal": ["capu_normal.jpeg", "assets/capu_normal.jpeg"],
    "alerta": ["capu_alerta.jpeg", "assets/capu_alerta.jpeg"],
}

AUDIOS_CAPUCHINO = {
    "miau": ["mahullido-capu.mp3", "assets/mahullido-capu.mp3", "capuchino.m4a"],
    "alerta": ["capu_alerta.wav", "capu_alerta.mp3", "assets/capu_alerta.wav"],
    "bien": ["capu_bien.wav", "capu_bien.mp3", "assets/capu_bien.wav"],
    "saludo": ["capu_saludo.wav", "capu_saludo.mp3", "assets/capu_saludo.wav"],
}


def cargar_medio_capu(gesto: str):
    orden = [gesto, "normal", "hablando", "alerta"]
    for g in orden:
        ruta = buscar_archivo_existente(ESTADOS_CAPUCHINO.get(g, []))
        if ruta:
            ext = os.path.splitext(ruta)[1].lower()
            mime = "image/gif" if ext == ".gif" else ("image/png" if ext == ".png" else "image/jpeg")
            with open(ruta, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("utf-8")
            return f"data:{mime};base64,{b64}", ruta, (ext == ".gif")
    return "", None, False


def resolver_gesto_capu(consulta: str, disponible_mes: float, total_gastos: float, total_ingresos: float, gesto_gemini: str = "") -> str:
    if gesto_gemini in ("caminando", "hablando", "curioso", "molesto"):
        return gesto_gemini
    q = normalizar_texto(consulta)
    if q:
        if any(k in q for k in ["pasado", "exceso", "deuda", "error", "problema", "sobregiro", "mal", "reclamo"]):
            return "molesto"
        if any(k in q for k in ["como", "cuanto", "iva", "solca", "cuota", "cuotas", "ahorr", "extra", "prestamo", "que pasa"]):
            return "curioso"
        return "hablando"
    if disponible_mes < 0:
        return "molesto"
    if total_gastos > 0 or total_ingresos > 0:
        return "hablando"
    return "caminando"


def mostrar_capu_burbuja(mensaje: str, gesto: str = "hablando"):
    img_uri, _, es_gif = cargar_medio_capu(gesto)
    anim_css = {
        "caminando": "none" if es_gif else "caminar 3.2s ease-in-out infinite alternate",
        "hablando": "none" if es_gif else "hablarRebote 0.9s ease-in-out infinite",
        "curioso": "none" if es_gif else "curiosoInclinar 1.6s ease-in-out infinite",
        "molesto": "none" if es_gif else "alertaTemblor 0.55s ease-in-out infinite",
    }.get(gesto, "none")

    avatar_html = (
        f'<img src="{img_uri}" alt="Capu" style="width:84px;height:84px;border-radius:50%;object-fit:cover;border:3px solid #f59e0b;background:#fef3c7;" />'
        if img_uri
        else '<div style="width:84px;height:84px;border-radius:50%;background:#fef3c7;border:3px solid #f59e0b;display:flex;align-items:center;justify-content:center;font-size:42px;">🐱</div>'
    )

    html_capu = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8" />
      <style>
        * {{ box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
        .escena-capu {{
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: 14px;
          padding: 14px 18px;
          background: #fffbeb;
          border-radius: 16px;
          border: 1px solid #fde68a;
          width: 100%;
          overflow: hidden;
        }}
        .capu-anim {{
          animation: {anim_css};
          flex-shrink: 0;
        }}
        .capu-badge {{
          display: block;
          text-align: center;
          margin-top: 4px;
          font-size: 10px;
          font-weight: 700;
          text-transform: uppercase;
          color: #92400e;
          letter-spacing: 0.04em;
        }}
        .burbuja-wrap {{
          flex: 1 1 240px;
          min-width: 0;
        }}
        .burbuja {{
          background: #ffffff;
          border: 2px solid #0f172a;
          border-radius: 14px;
          padding: 12px 16px;
          color: #0f172a;
          font-size: 14px;
          line-height: 1.45;
          box-shadow: 0 4px 12px rgba(15, 23, 42, 0.07);
          word-wrap: break-word;
        }}
        @keyframes caminar {{
          0% {{ transform: translateX(0px); }}
          100% {{ transform: translateX(18px); }}
        }}
        @keyframes hablarRebote {{
          0%, 100% {{ transform: translateY(0px) scale(1); }}
          50% {{ transform: translateY(-5px) scale(1.03); }}
        }}
        @keyframes curiosoInclinar {{
          0%, 100% {{ transform: rotate(0deg); }}
          50% {{ transform: rotate(-6deg); }}
        }}
        @keyframes alertaTemblor {{
          0%, 100% {{ transform: translateX(0px) rotate(0deg); }}
          25% {{ transform: translateX(-3px) rotate(-2deg); }}
          75% {{ transform: translateX(3px) rotate(2deg); }}
        }}
      </style>
    </head>
    <body>
      <div class="escena-capu">
        <div class="capu-anim">
          {avatar_html}
          <span class="capu-badge">CAPU · {gesto}</span>
        </div>
        <div class="burbuja-wrap">
          <div class="burbuja" id="burbuja-capu-txt"></div>
        </div>
      </div>
      <script>
        (function() {{
          const fullText = {json.dumps(mensaje)};
          const el = document.getElementById("burbuja-capu-txt");
          let i = 0;
          function step() {{
            if (i <= fullText.length) {{
              el.textContent = fullText.slice(0, i);
              i++;
              setTimeout(step, 14);
            }}
          }}
          step();
        }})();
      </script>
    </body>
    </html>
    """
    components.html(html_capu, height=138, scrolling=False)


def capuchino_habla(texto_respaldo, tipo_voz="saludo"):
    ruta_miau = buscar_archivo_existente(AUDIOS_CAPUCHINO["miau"])
    ruta_voz = buscar_archivo_existente(AUDIOS_CAPUCHINO.get(tipo_voz, []))

    miau_uri = archivo_a_data_uri(ruta_miau)
    voz_uri = archivo_a_data_uri(ruta_voz)

    js_code = f"""
    <script>
        (function() {{
            const miauSrc = {json.dumps(miau_uri)};
            const vozSrc = {json.dumps(voz_uri)};
            const textoFallback = {json.dumps(texto_respaldo)};

            function hablarConNavegador() {{
                if (!("speechSynthesis" in window)) return;
                window.speechSynthesis.cancel();
                const msg = new SpeechSynthesisUtterance(textoFallback);
                msg.lang = "es-EC";
                msg.pitch = 1.15;
                msg.rate = 0.98;
                window.speechSynthesis.speak(msg);
            }}

            function reproducirVozGrabada() {{
                if (vozSrc) {{
                    const audioVoz = new Audio(vozSrc);
                    audioVoz.play().catch(() => hablarConNavegador());
                }} else {{
                    hablarConNavegador();
                }}
            }}

            if (miauSrc) {{
                const audioMiau = new Audio(miauSrc);
                audioMiau.volume = 0.85;
                audioMiau.onended = () => setTimeout(reproducirVozGrabada, 200);
                audioMiau.play().catch(() => reproducirVozGrabada());
            }} else {{
                reproducirVozGrabada();
            }}
        }})();
    </script>
    """
    components.html(js_code, height=0)


# ---------------------------------------------------------
# SPEECH-TO-TEXT (DICTADO POR VOZ) + PARSER CON GEMINI / LOCAL
# ---------------------------------------------------------
def componente_dictado_voz(clave: str = "dictado_capu"):
    html_stt = f"""
    <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:4px 0 8px 0;">
      <button type="button" id="btn-stt-{clave}" onclick="iniciarDictado_{clave}()"
        style="background:#0f172a;color:#fff;border:none;border-radius:8px;padding:7px 12px;font-size:12px;font-weight:600;cursor:pointer;">
        🎙️ Dictar por voz (Speech-to-Text)
      </button>
      <span id="estado-stt-{clave}" style="font-size:12px;color:#475569;">Listo para dictar</span>
    </div>
    <script>
      function iniciarDictado_{clave}() {{
        const statusEl = document.getElementById("estado-stt-{clave}");
        const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!SpeechRec) {{
          statusEl.textContent = "Tu navegador no soporta Speech-to-Text; escribe la frase abajo.";
          return;
        }}
        const rec = new SpeechRec();
        rec.lang = "es-EC";
        rec.interimResults = false;
        rec.maxAlternatives = 1;
        statusEl.textContent = "Escuchando...";
        rec.onresult = function(event) {{
          const transcript = event.results[0][0].transcript || "";
          statusEl.textContent = "Escuchado: \\"" + transcript + "\\"";
          const inputs = window.parent.document.querySelectorAll('input[type="text"]');
          for (const inp of inputs) {{
            if (inp.placeholder && inp.placeholder.includes("Supermaxi")) {{
              const nativeSetter = Object.getOwnPropertyDescriptor(window.parent.HTMLInputElement.prototype, "value").set;
              nativeSetter.call(inp, transcript);
              inp.dispatchEvent(new Event("input", {{ bubbles: true }}));
              inp.dispatchEvent(new Event("change", {{ bubbles: true }}));
              break;
            }}
          }}
        }};
        rec.onerror = function(e) {{
          statusEl.textContent = "Error de voz (" + (e.error || "micrófono") + "). Escribe la frase abajo.";
        }};
        rec.start();
      }}
    </script>
    """
    components.html(html_stt, height=46, scrolling=False)


def desglosar_frase_gasto(frase: str, tarjetas_lista: list) -> dict:
    api_key = obtener_api_key_gemini()
    if genai is not None and api_key:
        try:
            client = genai.Client(api_key=api_key)
            nombres_t = [t.get("nombre", "") for t in tarjetas_lista if t.get("nombre")]
            prompt = (
                f"Extrae los datos de esta compra en español: '{frase}'. "
                f"Tarjetas disponibles: {nombres_t}. "
                "Responde SOLO en JSON válido con las llaves: "
                "concepto (string), monto (number), cuotas (integer >= 1), "
                "es_recurrente (boolean), tipo_pago ('credito' | 'debito' | 'efectivo' | 'transferencia'), "
                "tarjeta_nombre (string), incluye_iva ('Sin IVA / Exento' | 'Ya incluye IVA' | 'Sumar IVA (15%)'), aplica_solca (boolean)."
            )
            resp = client.models.generate_content(model=MODELO_GEMINI, contents=prompt)
            raw = (resp.text or "").strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                data = json.loads(match.group(0))
                return {
                    "concepto": str(data.get("concepto") or frase).strip()[:60],
                    "monto": float(data.get("monto") or 0.0),
                    "cuotas": max(1, int(data.get("cuotas") or 1)),
                    "es_recurrente": bool(data.get("es_recurrente", False)),
                    "tipo_pago": str(data.get("tipo_pago") or "efectivo"),
                    "tarjeta_nombre": str(data.get("tarjeta_nombre") or ""),
                    "incluye_iva": str(data.get("incluye_iva") or "Sin IVA / Exento"),
                    "aplica_solca": bool(data.get("aplica_solca", False)),
                }
        except Exception:
            pass

    # Respaldo local sin API
    norm = normalizar_texto(frase)
    m_monto = re.search(r"(\d+(?:[.,]\d+)?)", norm)
    monto = float(m_monto.group(1).replace(",", ".")) if m_monto else 0.0
    m_cuotas = re.search(r"(?:a\s+)?(\d+)\s*(?:cuotas?|meses?)", norm)
    cuotas = max(1, int(m_cuotas.group(1))) if m_cuotas else 1

    tarjeta_match = ""
    for t in tarjetas_lista:
        tn = t.get("nombre", "")
        if tn and normalizar_texto(tn) in norm:
            tarjeta_match = tn
            break

    tipo_pago = "credito" if (tarjeta_match or cuotas > 1 or "tarjeta" in norm or "credito" in norm) else "efectivo"
    if "debito" in norm:
        tipo_pago = "debito"
    elif "transferencia" in norm:
        tipo_pago = "transferencia"

    concepto_limpio = re.sub(r"\b(compre|gaste|pague|de|dolares?|\$|a|\d+|cuotas?|meses?|con|en|tarjeta)\b", " ", norm)
    concepto_limpio = " ".join(concepto_limpio.split()).title() or "Compra dictada"

    return {
        "concepto": concepto_limpio[:60],
        "monto": monto,
        "cuotas": cuotas,
        "es_recurrente": any(w in norm for w in ["recurrente", "suscripcion", "mensual"]),
        "tipo_pago": tipo_pago,
        "tarjeta_nombre": tarjeta_match,
        "incluye_iva": "Sumar IVA (15%)" if "mas iva" in norm or "sumar iva" in norm else "Sin IVA / Exento",
        "aplica_solca": "solca" in norm,
    }


def responder_consulta_capu(pregunta: str, contexto: dict) -> tuple[str, str]:
    api_key = obtener_api_key_gemini()
    if genai is not None and api_key:
        try:
            client = genai.Client(api_key=api_key)
            prompt = (
                "Eres Capu, un gato asistente financiero claro, amable y directo en español. "
                "Responde de forma breve y práctica usando estos datos reales del usuario: "
                f"{json.dumps(contexto, ensure_ascii=False)}. "
                f"Pregunta del usuario: {pregunta}. "
                "Devuelve SOLO un JSON con dos claves: 'respuesta' (string) y 'gesto' ('hablando' | 'curioso' | 'molesto' | 'caminando')."
            )
            resp = client.models.generate_content(model=MODELO_GEMINI, contents=prompt)
            raw = (resp.text or "").strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                obj = json.loads(match.group(0))
                gesto_out = obj.get("gesto", "hablando")
                if gesto_out not in ("hablando", "curioso", "molesto", "caminando"):
                    gesto_out = "hablando"
                return str(obj.get("respuesta") or "").strip(), gesto_out
        except Exception:
            pass

    q = normalizar_texto(pregunta)
    disp = contexto.get("disponible_mes", 0.0)
    tope_m = contexto.get("limite_gasto_mensual", 0.0)
    tope_q = contexto.get("limite_gasto_quincenal", 0.0)
    ahorro = contexto.get("ahorro_proyectado_mes", 0.0)
    iva_tot = contexto.get("total_iva_mes", 0.0)
    solca_tot = contexto.get("total_solca_mes", 0.0)
    pend_rec = contexto.get("prestamos_pendientes_recibir", 0.0)
    pend_pag = contexto.get("prestamos_pendientes_pagar", 0.0)

    if "quincena" in q:
        return f"¡Miau! Tu tope quincenal referencial es ${tope_q:,.2f} (mitad de tu tope mensual de ${tope_m:,.2f}).", "curioso"
    if "iva" in q or "solca" in q:
        return f"¡Miau! En este mes llevas ${iva_tot:,.2f} de IVA (15%) y ${solca_tot:,.2f} de SOLCA (0.5%).", "curioso"
    if "ahorr" in q or "extra" in q:
        return f"¡Miau! Tu ahorro proyectado del mes es ${ahorro:,.2f}. Si entra un extra y tienes activada la regla de ahorro, va directo a cuidar tu colchón.", "hablando"
    if "prestamo" in q or "deben" or "debo" in q:
        return f"¡Miau! Por cobrar/recibir tienes ${pend_rec:,.2f} y por pagar tienes ${pend_pag:,.2f}.", "curioso"
    if disp < 0:
        return f"¡Miau, ojo! Estás pasado por ${abs(disp):,.2f} respecto a tu cupo mensual de ${tope_m:,.2f}.", "molesto"
    return f"¡Miau! Te quedan ${disp:,.2f} disponibles de tu cupo mensual de ${tope_m:,.2f} y tu ahorro proyectado es ${ahorro:,.2f}.", "hablando"


# ---------------------------------------------------------
# AUTENTICACIÓN Y BASE DE DATOS LOCAL / FIRESTORE
# ---------------------------------------------------------
def hash_password(password: str, salt: str | None = None) -> str:
    if not salt:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120000)
    return f"{salt}${dk.hex()}"


def verificar_password(password: str, almacenado: str) -> bool:
    if not almacenado:
        return False
    if "$" not in almacenado:
        return hmac.compare_digest(password, almacenado)
    salt, hex_hash = almacenado.split("$", 1)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120000)
    return hmac.compare_digest(dk.hex(), hex_hash)


def cargar_usuarios():
    if os.path.exists(ARCH_USUARIOS):
        try:
            with open(ARCH_USUARIOS, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def guardar_usuarios(usuarios):
    with open(ARCH_USUARIOS, "w", encoding="utf-8") as f:
        json.dump(usuarios, f, ensure_ascii=False, indent=4)


def obtener_nombre_archivo_usuario(correo):
    correo_limpio = "".join(c for c in correo if c.isalnum() or c in ("@", ".", "_")).replace("@", "_at_").replace(".", "_")
    return f"datos_user_{correo_limpio}.json"


def cargar_datos_usuario(correo):
    archivo = obtener_nombre_archivo_usuario(correo)
    base_vacia = {
        "gastos": [],
        "ingresos": [],
        "prestamos": [],
        "config_modulos": [],
        "tarjetas": tarjetas_por_defecto(),
        "ingreso_base": 0.0,
        "porcentaje_gasto": 60,
        "extras_al_ahorro": True,
    }
    if os.path.exists(archivo):
        try:
            with open(archivo, "r", encoding="utf-8") as f:
                datos = json.load(f)
                return {
                    "gastos": datos.get("gastos", []),
                    "ingresos": datos.get("ingresos", []),
                    "prestamos": datos.get("prestamos", []),
                    "config_modulos": datos.get("config_modulos", []),
                    "tarjetas": datos.get("tarjetas") or tarjetas_por_defecto(),
                    "ingreso_base": float(datos.get("ingreso_base", 0.0)),
                    "porcentaje_gasto": int(datos.get("porcentaje_gasto", 60)),
                    "extras_al_ahorro": bool(datos.get("extras_al_ahorro", True)),
                }
        except Exception:
            pass
    return base_vacia


def guardar_datos_usuario(correo, gastos, ingresos, config_modulos, tarjetas, prestamos=None, reglas=None):
    archivo = obtener_nombre_archivo_usuario(correo)
    actual = cargar_datos_usuario(correo)
    reglas_final = reglas or {
        "ingreso_base": actual.get("ingreso_base", 0.0),
        "porcentaje_gasto": actual.get("porcentaje_gasto", 60),
        "extras_al_ahorro": actual.get("extras_al_ahorro", True),
    }
    datos_dict = {
        "gastos": gastos,
        "ingresos": ingresos,
        "prestamos": prestamos if prestamos is not None else actual.get("prestamos", []),
        "config_modulos": config_modulos,
        "tarjetas": tarjetas,
        "ingreso_base": float(reglas_final.get("ingreso_base", 0.0)),
        "porcentaje_gasto": int(reglas_final.get("porcentaje_gasto", 60)),
        "extras_al_ahorro": bool(reglas_final.get("extras_al_ahorro", True)),
    }
    with open(archivo, "w", encoding="utf-8") as f:
        json.dump(datos_dict, f, ensure_ascii=False, indent=4)


# ---------------------------------------------------------
# ESTADO DE SESIÓN INICIAL
# ---------------------------------------------------------
if "autenticado" not in st.session_state:
    st.session_state["autenticado"] = False
if "usuario_actual" not in st.session_state:
    st.session_state["usuario_actual"] = None
if "consulta_capu" not in st.session_state:
    st.session_state["consulta_capu"] = ""
if "respuesta_capu" not in st.session_state:
    st.session_state["respuesta_capu"] = ""
if "gesto_gemini" not in st.session_state:
    st.session_state["gesto_gemini"] = ""
if "borrador_voz" not in st.session_state:
    st.session_state["borrador_voz"] = None


# ---------------------------------------------------------
# PÁGINA 1: INICIO DE SESIÓN / REGISTRO
# ---------------------------------------------------------
if not st.session_state["autenticado"]:
    mostrar_hero_capu(usuario_nombre="Invitado")
    st.title("🐱 Acceso al Sistema de Control Financiero")
    st.markdown("¡Miau! Inicia sesión o crea tu cuenta para que **Capuchino** organice tus cuentas, tarjetas y préstamos.")

    tab_login, tab_registro = st.tabs(["🔑 Iniciar Sesión", "📝 Crear Cuenta"])
    usuarios = cargar_usuarios()

    with tab_login:
        with st.form("form_login", clear_on_submit=False):
            login_correo = st.text_input("Correo Electrónico:", key="login_email").lower().strip()
            login_pass = st.text_input("Contraseña:", type="password", key="login_pass")
            btn_login = st.form_submit_button("Iniciar Sesión", type="primary")

        if btn_login:
            if login_correo in usuarios and verificar_password(login_pass, usuarios[login_correo]["password"]):
                if "$" not in usuarios[login_correo]["password"]:
                    usuarios[login_correo]["password"] = hash_password(login_pass)
                    guardar_usuarios(usuarios)

                st.session_state["autenticado"] = True
                st.session_state["usuario_actual"] = login_correo
                datos_u = cargar_datos_usuario(login_correo)
                st.session_state["datos_gastos"] = datos_u["gastos"]
                st.session_state["datos_ingresos"] = datos_u["ingresos"]
                st.session_state["prestamos"] = datos_u["prestamos"]
                st.session_state["config_modulos"] = datos_u["config_modulos"]
                st.session_state["tarjetas"] = datos_u["tarjetas"]
                st.session_state["ingreso_base"] = datos_u["ingreso_base"]
                st.session_state["porcentaje_gasto"] = datos_u["porcentaje_gasto"]
                st.session_state["extras_al_ahorro"] = datos_u["extras_al_ahorro"]
                st.rerun()
            else:
                st.error("Correo o contraseña incorrectos.")

    with tab_registro:
        with st.form("form_registro", clear_on_submit=False):
            reg_nombre = st.text_input("Nombre y Apellido:", key="reg_nombre")
            reg_correo = st.text_input("Correo Electrónico:", key="reg_email").lower().strip()
            reg_pass = st.text_input("Contraseña:", type="password", key="reg_pass")
            reg_pass_conf = st.text_input("Confirmar Contraseña:", type="password", key="reg_pass_conf")
            btn_registro = st.form_submit_button("Crear Cuenta", type="primary")

        if btn_registro:
            if not reg_nombre.strip() or not reg_correo.strip() or not reg_pass:
                st.error("Por favor completa todos los campos.")
            elif reg_pass != reg_pass_conf:
                st.error("Las contraseñas no coinciden.")
            elif reg_correo in usuarios:
                st.error("Este correo electrónico ya está registrado.")
            else:
                usuarios[reg_correo] = {
                    "nombre": reg_nombre.strip(),
                    "password": hash_password(reg_pass),
                }
                guardar_usuarios(usuarios)
                st.session_state["autenticado"] = True
                st.session_state["usuario_actual"] = reg_correo
                st.session_state["datos_gastos"] = []
                st.session_state["datos_ingresos"] = []
                st.session_state["prestamos"] = []
                st.session_state["config_modulos"] = []
                st.session_state["tarjetas"] = tarjetas_por_defecto()
                st.session_state["ingreso_base"] = 0.0
                st.session_state["porcentaje_gasto"] = 60
                st.session_state["extras_al_ahorro"] = True
                st.rerun()

    st.stop()


# ---------------------------------------------------------
# PÁGINA 2: CONFIGURACIÓN INICIAL DE MÓDULOS Y TARJETAS
# ---------------------------------------------------------
usuarios = cargar_usuarios()
nombre_usuario = usuarios.get(st.session_state["usuario_actual"], {}).get("nombre", "Usuario")

if not st.session_state.get("config_modulos"):
    mostrar_hero_capu(usuario_nombre=nombre_usuario)
    st.title(f"🐱 ¡Bienvenido a tu Sistema de Control Financiero, {nombre_usuario}!")
    st.markdown("### 🛠️ Personaliza tus módulos y tarjetas de crédito")

    c1, c2 = st.columns(2)
    with c1:
        mod_credito = st.checkbox("💳 Tarjetas de Crédito", value=True)
        mod_debito = st.checkbox("🏦 Tarjetas de Débito / Cuentas", value=True)
        mod_efectivo = st.checkbox("💵 Pagos en Efectivo", value=True)
    with c2:
        mod_transf = st.checkbox("🔄 Transferencias Bancarias", value=True)
        mod_recurrentes = st.checkbox("🔁 Pagos Recurrentes Fijos", value=True)
        mod_prestamos = st.checkbox("🤝 Préstamos (Recibidos y Otorgados)", value=True)

    tarjetas_actuales = st.session_state.get("tarjetas") or tarjetas_por_defecto()
    tarjetas_edit = []
    if mod_credito:
        st.markdown("---")
        st.subheader("💳 Tarjetas de Crédito (Corte, Pago y Máximo a Pagar)")
        num_t = st.number_input("Cantidad de tarjetas:", min_value=1, max_value=10, value=len(tarjetas_actuales))
        for i in range(int(num_t)):
            base_t = tarjetas_actuales[i] if i < len(tarjetas_actuales) else {"nombre": f"Tarjeta {i+1}", "dia_corte": 19, "dia_pago": 10, "maximo_pagar": 400.0}
            tc1, tc2, tc3, tc4 = st.columns(4)
            with tc1:
                tn = st.text_input("Nombre:", value=base_t.get("nombre", f"Tarjeta {i+1}"), key=f"cfg_tn_{i}")
            with tc2:
                tdc = st.number_input("Día Corte:", min_value=1, max_value=31, value=int(base_t.get("dia_corte", 19)), key=f"cfg_tdc_{i}")
            with tc3:
                tdp = st.number_input("Día Pago:", min_value=1, max_value=31, value=int(base_t.get("dia_pago", 10)), key=f"cfg_tdp_{i}")
            with tc4:
                tmax = st.number_input("Máximo a Pagar ($):", min_value=0.0, step=25.0, value=float(base_t.get("maximo_pagar", 400.0)), key=f"cfg_tmax_{i}")
            tarjetas_edit.append({"nombre": tn.strip() or f"Tarjeta {i+1}", "dia_corte": int(tdc), "dia_pago": int(tdp), "maximo_pagar": float(tmax)})

    if st.button("🚀 Guardar Perfil y Continuar", type="primary"):
        mods = []
        if mod_credito:
            mods.append("Tarjetas de Crédito")
        if mod_debito:
            mods.append("Tarjetas de Débito")
        if mod_efectivo:
            mods.append("Pagos en Efectivo")
        if mod_transf:
            mods.append("Transferencias")
        if mod_recurrentes:
            mods.append("Pagos Recurrentes")
        if mod_prestamos:
            mods.append("Préstamos")

        if not mods:
            st.warning("Selecciona al menos un módulo.")
        else:
            st.session_state["config_modulos"] = mods
            st.session_state["tarjetas"] = tarjetas_edit
            guardar_datos_usuario(
                st.session_state["usuario_actual"],
                st.session_state["datos_gastos"],
                st.session_state["datos_ingresos"],
                st.session_state["config_modulos"],
                st.session_state["tarjetas"],
                prestamos=st.session_state.get("prestamos", []),
                reglas={
                    "ingreso_base": st.session_state.get("ingreso_base", 0.0),
                    "porcentaje_gasto": st.session_state.get("porcentaje_gasto", 60),
                    "extras_al_ahorro": st.session_state.get("extras_al_ahorro", True),
                },
            )
            st.rerun()

    st.stop()


# ---------------------------------------------------------
# BARRA LATERAL Y PERÍODO ACTIVO
# ---------------------------------------------------------
meses_es = [
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
]
hoy = hoy_local()

st.sidebar.title(f"👤 {nombre_usuario}")
st.sidebar.caption(f"📧 {st.session_state['usuario_actual']}")

if st.sidebar.button("⚙️ Reconfigurar Módulos y Tarjetas"):
    st.session_state["config_modulos"] = []
    st.rerun()

if st.sidebar.button("🚪 Cerrar Sesión"):
    st.session_state["autenticado"] = False
    st.session_state["usuario_actual"] = None
    st.rerun()

st.sidebar.markdown("---")
st.sidebar.subheader("📅 Período")
mes_idx = st.sidebar.selectbox("Mes:", list(range(12)), index=hoy.month - 1, format_func=lambda i: meses_es[i])
mes_seleccionado = mes_idx + 1
nombre_mes = meses_es[mes_idx]
anio_seleccionado = st.sidebar.selectbox("Año:", list(range(2024, 2036)), index=max(0, min(11, hoy.year - 2024)))

st.sidebar.markdown("---")
st.sidebar.subheader("🎯 Presupuesto y Ahorro")
ingreso_base = st.sidebar.number_input("Ingreso mensual base ($):", min_value=0.0, step=10.0, value=float(st.session_state.get("ingreso_base", 0.0)))
porcentaje_gasto = st.sidebar.slider("% Límite de gasto base:", min_value=10, max_value=100, value=int(st.session_state.get("porcentaje_gasto", 60)), step=5)
extras_al_ahorro = st.sidebar.checkbox("Enviar 100% de ingresos extras al ahorro", value=bool(st.session_state.get("extras_al_ahorro", True)))

if (
    ingreso_base != st.session_state.get("ingreso_base")
    or porcentaje_gasto != st.session_state.get("porcentaje_gasto")
    or extras_al_ahorro != st.session_state.get("extras_al_ahorro")
):
    st.session_state["ingreso_base"] = ingreso_base
    st.session_state["porcentaje_gasto"] = porcentaje_gasto
    st.session_state["extras_al_ahorro"] = extras_al_ahorro
    guardar_datos_usuario(
        st.session_state["usuario_actual"],
        st.session_state["datos_gastos"],
        st.session_state["datos_ingresos"],
        st.session_state["config_modulos"],
        st.session_state["tarjetas"],
        prestamos=st.session_state.get("prestamos", []),
        reglas={
            "ingreso_base": ingreso_base,
            "porcentaje_gasto": porcentaje_gasto,
            "extras_al_ahorro": extras_al_ahorro,
        },
    )

limite_gasto_mensual = ingreso_base * (porcentaje_gasto / 100.0)
limite_gasto_quincenal = limite_gasto_mensual / 2.0
ahorro_base_mensual = max(0.0, ingreso_base - limite_gasto_mensual)

st.sidebar.caption(f"Tope mensual: **${limite_gasto_mensual:,.2f}**")
st.sidebar.caption(f"Tope quincenal: **${limite_gasto_quincenal:,.2f}**")
st.sidebar.caption(f"Ahorro base: **${ahorro_base_mensual:,.2f}**")


# ---------------------------------------------------------
# CÁLCULOS DEL MES (INGRESOS, GASTOS, IMPUESTOS, TARJETAS)
# ---------------------------------------------------------
ingresos_mes = [
    i for i in st.session_state.get("datos_ingresos", [])
    if str(i.get("Ciclo_Mes")) == str(mes_seleccionado) and str(i.get("Año")) == str(anio_seleccionado)
]
ingresos_registrados_mes = sum(float(i.get("Monto", 0.0)) for i in ingresos_mes)
extras_mes = max(0.0, ingresos_registrados_mes - ingreso_base) if ingreso_base > 0 else ingresos_registrados_mes
total_ingresos = ingreso_base + extras_mes if ingreso_base > 0 else ingresos_registrados_mes
ahorro_proyectado_mes = ahorro_base_mensual + (extras_mes if extras_al_ahorro else 0.0)

gastos_proyectados = []
total_gastos = 0.0
total_iva_mes = 0.0
total_solca_mes = 0.0
consumo_por_tarjeta = {t.get("nombre", ""): 0.0 for t in st.session_state.get("tarjetas", [])}

for g in st.session_state.get("datos_gastos", []):
    f_inicio = datetime.strptime(g["fecha_inicio"], "%Y-%m-%d").date()
    meses_diff = (anio_seleccionado - f_inicio.year) * 12 + (mes_seleccionado - f_inicio.month)
    c_tot = max(1, int(g.get("cuota_total", 1)))
    c_ini = max(1, int(g.get("cuota_inicial", 1)))

    incluir = False
    etiqueta_cuota = "Contado"
    if g.get("es_recurrente", False):
        if date(anio_seleccionado, mes_seleccionado, 1) >= date(f_inicio.year, f_inicio.month, 1):
            cuota_act = min(c_ini + meses_diff, c_tot)
            etiqueta_cuota = f"Recurrente ({cuota_act}/{c_tot})"
            incluir = True
    else:
        cuota_actual = c_ini + meses_diff
        if 1 <= cuota_actual <= c_tot:
            etiqueta_cuota = f"Cuota {cuota_actual} de {c_tot}"
            incluir = True

    if incluir:
        m_cuota = float(g.get("monto_cuota", 0.0))
        factor = (m_cuota / float(g.get("monto_cuota_total_orig", m_cuota))) if float(g.get("monto_cuota_total_orig", m_cuota)) > 0 else 1.0
        iva_m = float(g.get("iva_15", 0.0)) * factor
        solca_m = float(g.get("solca_05", 0.0)) * factor
        sub_m = max(0.0, m_cuota - iva_m - solca_m)

        anio_fin, mes_fin = sumar_meses(f_inicio.year, f_inicio.month, max(0, c_tot - c_ini))
        cierre_txt = f"{meses_es[mes_fin - 1][:3]} {anio_fin}"

        gastos_proyectados.append({
            "Concepto": g["descripcion"],
            "Medio de Pago": g["medio_pago"],
            "Cuota Progreso": etiqueta_cuota,
            "Cierre": cierre_txt,
            "Subtotal": round(sub_m, 2),
            "IVA (15%)": round(iva_m, 2),
            "SOLCA (0.5%)": round(solca_m, 2),
            "Monto a Pagar": round(m_cuota, 2),
        })
        total_gastos += m_cuota
        total_iva_mes += iva_m
        total_solca_mes += solca_m

        for t_nom in consumo_por_tarjeta:
            if t_nom and t_nom.lower() in str(g.get("medio_pago", "")).lower():
                consumo_por_tarjeta[t_nom] += m_cuota

tope_referencia = limite_gasto_mensual if limite_gasto_mensual > 0 else total_ingresos
disponible_mes = tope_referencia - total_gastos
balance_neto = total_ingresos - total_gastos

tarjetas_enriquecidas = []
for t in st.session_state.get("tarjetas", []):
    nom = t.get("nombre", "Tarjeta")
    cons = round(consumo_por_tarjeta.get(nom, 0.0), 2)
    max_p = float(t.get("maximo_pagar", 0.0))
    tarjetas_enriquecidas.append({
        "nombre": nom,
        "dia_corte": int(t.get("dia_corte", 19)),
        "dia_pago": int(t.get("dia_pago", 10)),
        "maximo_pagar": max_p,
        "consumo_actual": cons,
        "disponible_tarjeta": round(max(0.0, max_p - cons), 2) if max_p > 0 else 0.0,
    })


# ---------------------------------------------------------
# HERO DE INICIO CON FONDO DE CAPU + BURBUJA Y CONSULTA IA
# ---------------------------------------------------------
mostrar_hero_capu(usuario_nombre=nombre_usuario, mes_txt=nombre_mes, anio_txt=str(anio_seleccionado))

st.markdown("---")
st.subheader("🐱 Capu — Asistente Financiero")

if st.session_state["respuesta_capu"]:
    mensaje_burbuja = st.session_state["respuesta_capu"]
elif disponible_mes < 0:
    mensaje_burbuja = f"¡Miau, {nombre_usuario}! En {nombre_mes} {anio_seleccionado} superaste tu cupo por ${abs(disponible_mes):,.2f}. Llevas ${total_gastos:,.2f} de gastos."
elif total_gastos > 0 or total_ingresos > 0:
    mensaje_burbuja = f"¡Miau, {nombre_usuario}! En {nombre_mes} {anio_seleccionado} llevas ${total_gastos:,.2f} gastados, ${disponible_mes:,.2f} disponibles y ${ahorro_proyectado_mes:,.2f} de ahorro proyectado."
else:
    mensaje_burbuja = f"¡Miau, {nombre_usuario}! Listo para revisar {nombre_mes} {anio_seleccionado}. Tope mensual: ${limite_gasto_mensual:,.2f} | Quincenal: ${limite_gasto_quincenal:,.2f}."

contexto_capu = {
    "usuario": nombre_usuario,
    "mes": nombre_mes,
    "anio": anio_seleccionado,
    "total_ingresos": round(total_ingresos, 2),
    "total_gastos": round(total_gastos, 2),
    "limite_gasto_mensual": round(limite_gasto_mensual, 2),
    "limite_gasto_quincenal": round(limite_gasto_quincenal, 2),
    "disponible_mes": round(disponible_mes, 2),
    "ahorro_proyectado_mes": round(ahorro_proyectado_mes, 2),
    "total_iva_mes": round(total_iva_mes, 2),
    "total_solca_mes": round(total_solca_mes, 2),
    "prestamos_pendientes_recibir": round(sum(max(0.0, float(p.get("Monto_Total", 0.0)) - float(p.get("Monto_Pagado", 0.0))) for p in st.session_state.get("prestamos", []) if p.get("Tipo") == "Otorgado (Por cobrar)" and not p.get("Pagado")), 2),
    "prestamos_pendientes_pagar": round(sum(max(0.0, float(p.get("Monto_Total", 0.0)) - float(p.get("Monto_Pagado", 0.0))) for p in st.session_state.get("prestamos", []) if p.get("Tipo") == "Recibido (Por pagar)" and not p.get("Pagado")), 2),
}

gesto_activo = resolver_gesto_capu(
    st.session_state["consulta_capu"],
    disponible_mes,
    total_gastos,
    total_ingresos,
    st.session_state["gesto_gemini"],
)
mostrar_capu_burbuja(mensaje_burbuja, gesto_activo)

col_q1, col_q2, col_q3, col_q4 = st.columns([4, 1, 1, 1])
with col_q1:
    pregunta_val = st.text_input(
        "Pregúntale a Capu:",
        value=st.session_state["consulta_capu"],
        placeholder="Ej. ¿Cuánto me queda disponible? ¿Cómo va mi ahorro o préstamos?",
        label_visibility="collapsed",
    )
with col_q2:
    if st.button("💬 Preguntar", type="primary", use_container_width=True):
        st.session_state["consulta_capu"] = pregunta_val.strip()
        if st.session_state["consulta_capu"]:
            txt_r, g_r = responder_consulta_capu(st.session_state["consulta_capu"], contexto_capu)
            st.session_state["respuesta_capu"] = txt_r
            st.session_state["gesto_gemini"] = g_r
        st.rerun()
with col_q3:
    if st.button("🔊 Voz", use_container_width=True):
        tipo_v = "alerta" if disponible_mes < 0 else ("bien" if total_gastos > 0 or total_ingresos > 0 else "saludo")
        capuchino_habla(mensaje_burbuja, tipo_voz=tipo_v)
with col_q4:
    if st.button("🔄 Limpiar", use_container_width=True):
        st.session_state["consulta_capu"] = ""
        st.session_state["respuesta_capu"] = ""
        st.session_state["gesto_gemini"] = ""
        st.rerun()


# ---------------------------------------------------------
# MÉTRICAS CLAVE DEL MES
# ---------------------------------------------------------
st.markdown("---")
m1, m2, m3, m4 = st.columns(4)
with m1:
    st.metric("Gastos del Mes", f"${total_gastos:,.2f}", f"Tope: ${limite_gasto_mensual:,.2f}")
with m2:
    st.metric("Disponible del Cupo", f"${disponible_mes:,.2f}", f"Quincenal: ${limite_gasto_quincenal:,.2f}")
with m3:
    st.metric("Ahorro Proyectado", f"${ahorro_proyectado_mes:,.2f}", f"Extras: ${extras_mes:,.2f}")
with col_m4:
    st.metric("IVA (15%) Mes", f"${total_iva_mes:,.2f}", f"SOLCA: ${total_solca_mes:,.2f}")


# ---------------------------------------------------------
# RENDERIZADO DE PLANTILLA INDEX.HTML (SI EXISTE)
# ---------------------------------------------------------
if os.path.exists("index.html"):
    with open("index.html", "r", encoding="utf-8") as f:
        plantilla = Template(f.read())

    capu_b64, _, _ = cargar_medio_capu(gesto_activo)
    capu_raw_b64 = capu_b64.split(",", 1)[1] if "," in capu_b64 else ""

    html_final = plantilla.render(
        usuario=nombre_usuario,
        mes_nombre=nombre_mes,
        anio=anio_seleccionado,
        total_ingresos=total_ingresos,
        total_gastos=total_gastos,
        balance_neto=balance_neto,
        num_tarjetas=len(tarjetas_enriquecidas),
        gastos=gastos_proyectados,
        tarjetas=tarjetas_enriquecidas,
        capu_img_b64=capu_raw_b64,
    )
    components.html(html_final, height=740, scrolling=True)


# ---------------------------------------------------------
# REGISTRO CON DICTADO POR VOZ (SPEECH-TO-TEXT) + GASTOS / INGRESOS / PRÉSTAMOS
# ---------------------------------------------------------
st.markdown("---")
st.subheader("📝 Registrar Movimientos y Préstamos")

tab_g, tab_i, tab_p = st.tabs(["🛍️ Gastos (Voz / Manual)", "💵 Ingresos", "🤝 Préstamos"])

with tab_g:
    st.markdown("**Dictado por voz o frase rápida para que la IA rellene los campos:**")
    componente_dictado_voz("gasto_stt")
    frase_voz = st.text_input(
        "Frase dictada o escrita:",
        placeholder="Ej. Compré 45 dólares en Supermaxi con Pacificard a 3 cuotas",
        key="frase_voz_gasto",
    )
    if st.button("✨ Desglosar con IA y rellenar campos", key="btn_desglosar_voz"):
        if frase_voz.strip():
            st.session_state["borrador_voz"] = desglosar_frase_gasto(frase_voz.strip(), st.session_state.get("tarjetas", []))
            st.rerun()

    bv = st.session_state.get("borrador_voz") or {}

    opciones_pago = []
    if "Tarjetas de Crédito" in st.session_state["config_modulos"]:
        for t in st.session_state.get("tarjetas", []):
            opciones_pago.append(f"💳 Crédito: {t['nombre']}")
    if "Tarjetas de Débito" in st.session_state["config_modulos"]:
        opciones_pago.append("🏦 Tarjeta de Débito")
    if "Pagos en Efectivo" in st.session_state["config_modulos"]:
        opciones_pago.append("💵 Efectivo")
    if "Transferencias" in st.session_state["config_modulos"]:
        opciones_pago.append("🔄 Transferencia Bancaria")
    if "Pagos Recurrentes" in st.session_state["config_modulos"]:
        opciones_pago.append("🔁 Pago Recurrente Fijo")
    if not opciones_pago:
        opciones_pago = ["💵 Efectivo"]

    idx_medio_def = 0
    if bv.get("tarjeta_nombre"):
        for idx_m, op_m in enumerate(opciones_pago):
            if normalizar_texto(bv["tarjeta_nombre"]) in normalizar_texto(op_m):
                idx_medio_def = idx_m
                break
    elif bv.get("tipo_pago") == "debito":
        for idx_m, op_m in enumerate(opciones_pago):
            if "debito" in normalizar_texto(op_m):
                idx_medio_def = idx_m
                break
    elif bv.get("tipo_pago") == "transferencia":
        for idx_m, op_m in enumerate(opciones_pago):
            if "transferencia" in normalizar_texto(op_m):
                idx_medio_def = idx_m
                break

    gc1, gc2, gc3 = st.columns(3)
    with gc1:
        desc_g = st.text_input("Concepto / Establecimiento:", value=bv.get("concepto", ""), key="g_desc_input")
        monto_g = st.number_input("Monto ($):", min_value=0.0, step=1.0, value=float(bv.get("monto", 0.0)), key="g_monto_input")
        medio_g = st.selectbox("Medio de Pago:", opciones_pago, index=idx_medio_def, key="g_medio_input")
    with gc2:
        es_cred = "💳 Crédito:" in medio_g
        es_rec = "Recurrente" in medio_g or bool(bv.get("es_recurrente", False))
        cuotas_g = st.number_input("Número de Cuotas / Meses:", min_value=1, max_value=120, value=int(bv.get("cuotas", 1)), key="g_cuotas_input")
        cuota_ini_g = st.number_input("Cuota Actual:", min_value=1, max_value=120, value=1, key="g_cuota_ini_input")
        fecha_g = st.date_input("Fecha Inicio:", value=date(anio_seleccionado, mes_seleccionado, min(hoy.day, 28)), key="g_fecha_input")
    with gc3:
        opciones_iva = ["Sin IVA / Exento", "Ya incluye IVA", "Sumar IVA (15%)"]
        iva_def = bv.get("incluye_iva", "Sin IVA / Exento")
        idx_iva = opciones_iva.index(iva_def) if iva_def in opciones_iva else 0
        iva_g = st.radio("Manejo de IVA:", opciones_iva, index=idx_iva, key="g_iva_input")
        solca_g = st.checkbox("Aplica 0.5% SOLCA", value=bool(bv.get("aplica_solca", False)), key="g_solca_input") if es_cred else False

    if st.button("💾 Guardar Gasto", type="primary", key="btn_guardar_gasto_v2"):
        if not desc_g.strip() or monto_g <= 0:
            st.error("Ingresa un concepto y un monto mayor a $0.")
        else:
            if iva_g == "Sumar IVA (15%)":
                subtotal = monto_g
                iva_val = subtotal * 0.15
                total_con_iva = subtotal + iva_val
            elif iva_g == "Ya incluye IVA":
                subtotal = monto_g / 1.15
                iva_val = monto_g - subtotal
                total_con_iva = monto_g
            else:
                subtotal = monto_g
                iva_val = 0.0
                total_con_iva = monto_g

            solca_val = (subtotal * 0.005) if solca_g else 0.0
            total_final = total_con_iva + solca_val
            cuota_pagar = total_final if (es_rec or not es_cred) else (total_final / max(1, int(cuotas_g)))

            st.session_state["datos_gastos"].append({
                "id": int(datetime.now().timestamp() * 1000),
                "descripcion": desc_g.strip(),
                "monto_cuota": round(cuota_pagar, 2),
                "monto_cuota_total_orig": round(cuota_pagar, 2),
                "iva_15": round(iva_val, 2),
                "solca_05": round(solca_val, 2),
                "medio_pago": medio_g,
                "es_recurrente": es_rec,
                "cuota_inicial": int(cuota_ini_g),
                "cuota_total": int(cuotas_g),
                "fecha_inicio": fecha_g.strftime("%Y-%m-%d"),
            })
            st.session_state["borrador_voz"] = None
            guardar_datos_usuario(
                st.session_state["usuario_actual"],
                st.session_state["datos_gastos"],
                st.session_state["datos_ingresos"],
                st.session_state["config_modulos"],
                st.session_state["tarjetas"],
                prestamos=st.session_state.get("prestamos", []),
                reglas={
                    "ingreso_base": ingreso_base,
                    "porcentaje_gasto": porcentaje_gasto,
                    "extras_al_ahorro": extras_al_ahorro,
                },
            )
            st.success("✅ Gasto guardado.")
            st.rerun()

with tab_i:
    ic1, ic2, ic3 = st.columns(3)
    with ic1:
        fuente_i = st.text_input("Fuente de Ingreso:", placeholder="Ej. Sueldo, Trabajo Extra", key="i_fuente")
    with ic2:
        monto_i = st.number_input("Monto ($):", min_value=0.0, step=10.0, key="i_monto")
    with ic3:
        fecha_i = st.date_input("Fecha:", value=hoy, key="i_fecha")

    if st.button("💾 Guardar Ingreso", type="primary", key="btn_guardar_ingreso_v2"):
        if not fuente_i.strip() or monto_i <= 0:
            st.error("Ingresa fuente y monto mayor a $0.")
        else:
            st.session_state["datos_ingresos"].append({
                "id": int(datetime.now().timestamp() * 1000),
                "Ciclo_Mes": str(mes_seleccionado),
                "Año": str(anio_seleccionado),
                "Fuente": fuente_i.strip(),
                "Monto": round(float(monto_i), 2),
                "Fecha": fecha_i.strftime("%Y-%m-%d"),
            })
            guardar_datos_usuario(
                st.session_state["usuario_actual"],
                st.session_state["datos_gastos"],
                st.session_state["datos_ingresos"],
                st.session_state["config_modulos"],
                st.session_state["tarjetas"],
                prestamos=st.session_state.get("prestamos", []),
                reglas={
                    "ingreso_base": ingreso_base,
                    "porcentaje_gasto": porcentaje_gasto,
                    "extras_al_ahorro": extras_al_ahorro,
                },
            )
            st.success("✅ Ingreso guardado.")
            st.rerun()

with tab_p:
    st.markdown("**Registro de préstamos que recibes (por pagar) o que prestas a alguien (por cobrar):**")
    pc1, pc2, pc3, pc4 = st.columns(4)
    with pc1:
        tipo_p = st.selectbox("Tipo de préstamo:", ["Otorgado (Por cobrar)", "Recibido (Por pagar)"], key="p_tipo")
    with pc2:
        persona_p = st.text_input("Persona / Entidad:", placeholder="Ej. Juan Pérez / Banco", key="p_persona")
    with pc3:
        monto_p = st.number_input("Monto Total ($):", min_value=0.0, step=10.0, key="p_monto")
    with pc4:
        abono_ini_p = st.number_input("Abono / Pagado ya ($):", min_value=0.0, step=10.0, key="p_abono_ini")

    nota_p = st.text_input("Nota o fecha acordada:", placeholder="Ej. Me paga el 15 del mes", key="p_nota")

    if st.button("💾 Registrar Préstamo", type="primary", key="btn_guardar_prestamo"):
        if not persona_p.strip() or monto_p <= 0:
            st.error("Ingresa el nombre de la persona/entidad y un monto mayor a $0.")
        else:
            pagado_real = min(float(monto_p), float(abono_ini_p))
            pendiente_real = max(0.0, float(monto_p) - pagado_real)
            st.session_state.setdefault("prestamos", []).append({
                "id": int(datetime.now().timestamp() * 1000),
                "Tipo": tipo_p,
                "Persona": persona_p.strip(),
                "Monto_Total": round(float(monto_p), 2),
                "Monto_Pagado": round(pagado_real, 2),
                "Pagado": pendiente_real <= 0.009,
                "Nota": nota_p.strip(),
                "Fecha": hoy.strftime("%Y-%m-%d"),
            })
            guardar_datos_usuario(
                st.session_state["usuario_actual"],
                st.session_state["datos_gastos"],
                st.session_state["datos_ingresos"],
                st.session_state["config_modulos"],
                st.session_state["tarjetas"],
                prestamos=st.session_state["prestamos"],
                reglas={
                    "ingreso_base": ingreso_base,
                    "porcentaje_gasto": porcentaje_gasto,
                    "extras_al_ahorro": extras_al_ahorro,
                },
            )
            st.success("✅ Préstamo registrado.")
            st.rerun()

    prestamos_lista = st.session_state.get("prestamos", [])
    if prestamos_lista:
        filas_p = []
        for pr in prestamos_lista:
            mt = float(pr.get("Monto_Total", 0.0))
            mp = float(pr.get("Monto_Pagado", 0.0))
            pen = max(0.0, mt - mp)
            est = "Pagado ✅" if (pr.get("Pagado") or pen <= 0.009) else f"Pendiente (${pen:,.2f})"
            filas_p.append({
                "Tipo": pr.get("Tipo", ""),
                "Persona": pr.get("Persona", ""),
                "Monto Total": round(mt, 2),
                "Pagado / Cobrado": round(mp, 2),
                "Pendiente": round(pen, 2),
                "Estado": est,
                "Nota": pr.get("Nota", ""),
            })
        st.dataframe(pd.DataFrame(filas_p), use_container_width=True)

        mapa_p = {}
        for idx, pr in enumerate(prestamos_lista):
            m_tot = float(pr.get("Monto_Total", 0.0))
            m_pag = float(pr.get("Monto_Pagado", 0.0))
            m_pen = max(0.0, m_tot - m_pag)
            estado_txt = "Pagado" if (pr.get("Pagado") or m_pen <= 0.009) else f"Pendiente: ${m_pen:.2f}"
            etiqueta = f"#{idx + 1} | {pr.get('Tipo', '')} | {pr.get('Persona', '')} | Total: ${m_tot:.2f} | {estado_txt}"
            mapa_p[etiqueta] = pr["id"]

        sel_p_etiqueta = st.selectbox("Actualizar estado o abono de préstamo:", list(mapa_p.keys()), key="sel_prestamo_upd")
        sel_p_id = mapa_p[sel_p_etiqueta]
        pr_sel = next((x for x in prestamos_lista if x["id"] == sel_p_id), None)

        if pr_sel:
            uc1, uc2, uc3 = st.columns(3)
            with uc1:
                nuevo_pagado = st.number_input(
                    "Monto total pagado/cobrado ($):",
                    min_value=0.0,
                    max_value=float(pr_sel.get("Monto_Total", 0.0)),
                    value=min(float(pr_sel.get("Monto_Total", 0.0)), float(pr_sel.get("Monto_Pagado", 0.0))),
                    step=10.0,
                    key="upd_p_pagado",
                )
            with uc2:
                marcar_pagado = st.checkbox(
                    "Marcar como totalmente pagado",
                    value=bool(pr_sel.get("Pagado", False)) or (float(pr_sel.get("Monto_Pagado", 0.0)) >= float(pr_sel.get("Monto_Total", 0.0))),
                    key="upd_p_check",
                )
            with uc3:
                if st.button("🔄 Actualizar Préstamo", key="btn_upd_prestamo"):
                    mt_v = float(pr_sel.get("Monto_Total", 0.0))
                    mp_v = mt_v if marcar_pagado else float(nuevo_pagado)
                    pr_sel["Monto_Pagado"] = round(mp_v, 2)
                    pr_sel["Pagado"] = mp_v >= mt_v - 0.009
                    guardar_datos_usuario(
                        st.session_state["usuario_actual"],
                        st.session_state["datos_gastos"],
                        st.session_state["datos_ingresos"],
                        st.session_state["config_modulos"],
                        st.session_state["tarjetas"],
                        prestamos=st.session_state["prestamos"],
                        reglas={
                            "ingreso_base": ingreso_base,
                            "porcentaje_gasto": porcentaje_gasto,
                            "extras_al_ahorro": extras_al_ahorro,
                        },
                    )
                    st.rerun()
    else:
        st.info("No hay préstamos registrados todavía.")


# ---------------------------------------------------------
# RESUMEN, TABLAS Y EXPORTACIÓN (EXCEL + PDF)
# ---------------------------------------------------------
st.markdown("---")
st.subheader(f"📊 Resumen y Reportes — {nombre_mes} {anio_seleccionado}")

t_res_g, t_res_i = st.tabs(["🛍️ Gastos del Mes", "💵 Ingresos del Mes"])
with t_res_g:
    if gastos_proyectados:
        st.dataframe(pd.DataFrame(gastos_proyectados), use_container_width=True)
    else:
        st.info("Sin gastos proyectados en este mes.")
with t_res_i:
    if ingresos_mes:
        st.dataframe(pd.DataFrame(ingresos_mes)[["Fuente", "Monto", "Fecha"]], use_container_width=True)
    else:
        st.info("Sin ingresos registrados en este mes.")

col_ex1, col_ex2 = st.columns(2)
with col_ex1:
    buf_xlsx = io.BytesIO()
    hojas_usadas = set()
    with pd.ExcelWriter(buf_xlsx, engine="openpyxl") as writer:
        df_res = pd.DataFrame([{
            "Usuario": nombre_usuario,
            "Mes": nombre_mes,
            "Año": anio_seleccionado,
            "Ingresos": round(total_ingresos, 2),
            "Gastos": round(total_gastos, 2),
            "Disponible_Cupo": round(disponible_mes, 2),
            "Ahorro_Proyectado": round(ahorro_proyectado_mes, 2),
            "IVA_15": round(total_iva_mes, 2),
            "SOLCA_05": round(total_solca_mes, 2),
        }])
        df_res.to_excel(writer, sheet_name=nombre_hoja_excel("Resumen", hojas_usadas), index=False)
        if gastos_proyectados:
            pd.DataFrame(gastos_proyectados).to_excel(writer, sheet_name=nombre_hoja_excel("Gastos", hojas_usadas), index=False)
        if ingresos_mes:
            pd.DataFrame(ingresos_mes)[["Fuente", "Monto", "Fecha"]].to_excel(writer, sheet_name=nombre_hoja_excel("Ingresos", hojas_usadas), index=False)
        if st.session_state.get("prestamos"):
            pd.DataFrame(st.session_state["prestamos"]).to_excel(writer, sheet_name=nombre_hoja_excel("Prestamos", hojas_usadas), index=False)

    st.download_button(
        "📊 Descargar Excel (.xlsx)",
        data=buf_xlsx.getvalue(),
        file_name=f"FinanzaPro_{nombre_mes}_{anio_seleccionado}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )

with col_ex2:
    buf_pdf = io.BytesIO()
    pdf = canvas.Canvas(buf_pdf, pagesize=letter)
    width, height = letter

    # Encabezado azul marino
    pdf.setFillColor(colors.HexColor("#0f172a"))
    pdf.rect(0, height - 85, width, 85, fill=1, stroke=0)
    pdf.setFillColor(colors.white)
    pdf.setFont("Helvetica-Bold", 15)
    pdf.drawString(45, height - 42, f"Reporte Financiero Mensual — {nombre_mes} {anio_seleccionado}")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(45, height - 62, f"Usuario: {nombre_usuario}  |  Generado: {ahora_local_str()}")

    # Cajas de resumen
    y_box = height - 155
    cajas = [
        ("Ingresos del Mes", f"${total_ingresos:,.2f}", "#1d4ed8"),
        ("Gastos del Mes", f"${total_gastos:,.2f}", "#b91c1c"),
        ("Ahorro Proyectado", f"${ahorro_proyectado_mes:,.2f}", "#047857"),
    ]
    ancho_caja = 165
    for idx_b, (titulo_b, valor_b, hex_c) in enumerate(cajas):
        x_b = 45 + idx_b * (ancho_caja + 12)
        pdf.setFillColor(colors.HexColor("#f8fafc"))
        pdf.setStrokeColor(colors.HexColor(hex_c))
        pdf.roundRect(x_b, y_box, ancho_caja, 52, 6, fill=1, stroke=1)
        pdf.setFillColor(colors.HexColor("#475569"))
        pdf.setFont("Helvetica", 9)
        pdf.drawString(x_b + 10, y_box + 34, titulo_b)
        pdf.setFillColor(colors.HexColor(hex_c))
        pdf.setFont("Helvetica-Bold", 13)
        pdf.drawString(x_b + 10, y_box + 14, valor_b)

    y_cur = y_box - 28
    pdf.setFillColor(colors.HexColor("#0f172a"))
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(
        45,
        y_cur,
        f"Tope Mensual: ${limite_gasto_mensual:,.2f}  |  Quincenal: ${limite_gasto_quincenal:,.2f}  |  Disponible: ${disponible_mes:,.2f}",
    )
    y_cur -= 16
    pdf.setFont("Helvetica", 9)
    pdf.drawString(45, y_cur, f"IVA (15%) acumulado: ${total_iva_mes:,.2f}  |  SOLCA (0.5%) acumulado: ${total_solca_mes:,.2f}")
    y_cur -= 24

    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(45, y_cur, "Detalle de Gastos Proyectados:")
    y_cur -= 16
    pdf.setFont("Helvetica", 9)
    for gp in gastos_proyectados:
        if y_cur < 65:
            pdf.showPage()
            y_cur = height - 60
            pdf.setFont("Helvetica", 9)
        pdf.drawString(
            45,
            y_cur,
            f"• {str(gp['Concepto'])[:28]} | {str(gp['Medio de Pago'])[:20]} | {gp['Cuota Progreso']} | ${gp['Monto a Pagar']:,.2f}",
        )
        y_cur -= 14

    pdf.setFont("Helvetica-Oblique", 8)
    pdf.setFillColor(colors.HexColor("#64748b"))
    pdf.drawString(45, 35, "FinanzaPro con Capu — Control financiero personal.")
    pdf.save()

    st.download_button(
        "📄 Descargar PDF (.pdf)",
        data=buf_pdf.getvalue(),
        file_name=f"Reporte_FinanzaPro_{nombre_mes}_{anio_seleccionado}.pdf",
        mime="application/pdf",
        use_container_width=True,
    )
