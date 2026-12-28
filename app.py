import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta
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
    page_title="FinanzaPro — Control Financiero",
    layout="wide",
    initial_sidebar_state="collapsed",
)

ZONAS_HORARIAS_DISPONIBLES = [
    "America/Guayaquil",
    "Europe/Madrid",
    "Atlantic/Canary",
    "America/Bogota",
    "America/Mexico_City",
    "America/New_York",
]
ZONA_DEFECTO = "America/Guayaquil"
ARCH_USUARIOS = "usuarios_db.json"
MODELO_GEMINI = "gemini-2.5-flash-lite"


def obtener_zona_local() -> ZoneInfo:
    zona_str = st.session_state.get("zona_horaria", ZONA_DEFECTO)
    try:
        return ZoneInfo(str(zona_str))
    except Exception:
        return ZoneInfo(ZONA_DEFECTO)


def hoy_local() -> date:
    return datetime.now(obtener_zona_local()).date()


def ahora_local_str() -> str:
    return datetime.now(obtener_zona_local()).strftime("%Y-%m-%d %H:%M")


def normalizar_texto(texto: str) -> str:
    if not texto:
        return ""
    limpio = unicodedata.normalize("NFD", str(texto).lower().strip())
    limpio = "".join(c for c in limpio if unicodedata.category(c) != "Mn")
    return " ".join(limpio.split())


def limpiar_texto_pdf(texto: str) -> str:
    if not texto:
        return ""
    t = unicodedata.normalize("NFD", str(texto))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return t.encode("latin-1", "ignore").decode("latin-1").strip()


def nombre_hoja_excel(nombre: str, usados: set) -> str:
    limpio = re.sub(r'[\\/*?:\[\]]', "", str(nombre)).strip() or "Hoja"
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
            "dias_aviso": 4,
        },
        {
            "nombre": "Pacificard",
            "dia_corte": 24,
            "dia_pago": 15,
            "maximo_pagar": 400.0,
            "dias_aviso": 5,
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


def cargar_fondo_inicio_uri() -> str:
    rutas_fondo = [
        "fondo inicio.jpeg",
        "assets/fondo inicio.jpeg",
        "fondo_inicio.jpeg",
        "assets/fondo_inicio.jpeg",
        "fondo inicio.jpg",
        "assets/fondo inicio.jpg",
    ]
    for ruta in rutas_fondo:
        if os.path.exists(ruta):
            ext = os.path.splitext(ruta)[1].lower()
            mime = "image/png" if ext == ".png" else "image/jpeg"
            with open(ruta, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("utf-8")
            return f"data:{mime};base64,{b64}"
    return ""


def extraer_iva_gasto(g: dict) -> float:
    """Lee el valor de IVA de forma compatible con registros nuevos y antiguos."""
    if "IVA" in g:
        return float(g.get("IVA", 0.0))
    for k, v in g.items():
        if str(k).startswith("IVA"):
            try:
                return float(v)
            except Exception:
                return 0.0
    return 0.0


# ---------------------------------------------------------
# SEGURIDAD DE CONTRASEÑAS Y CONEXIÓN A CLOUD FIRESTORE
# ---------------------------------------------------------
def hash_password_seguro(password: str, salt_hex: str | None = None) -> str:
    if not salt_hex:
        salt_hex = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        120_000,
    )
    return f"{salt_hex}${dk.hex()}"


def verificar_password_seguro(password: str, guardado: str) -> bool:
    if not guardado:
        return False
    if "$" in guardado:
        salt_hex, hash_hex = guardado.split("$", 1)
        calculado = hash_password_seguro(password, salt_hex).split("$", 1)[1]
        return hmac.compare_digest(calculado, hash_hex)
    legacy_sha256 = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy_sha256, guardado) or hmac.compare_digest(password, guardado)


@st.cache_resource
def obtener_db_firestore():
    if not firebase_admin or not credentials or not firestore:
        return None
    try:
        if firebase_admin._apps:
            return firestore.client()

        cred_dict = None
        if "FIREBASE_SERVICE_ACCOUNT" in st.secrets:
            raw_sec = st.secrets["FIREBASE_SERVICE_ACCOUNT"]
            cred_dict = json.loads(raw_sec) if isinstance(raw_sec, str) else dict(raw_sec)
        elif os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON"):
            cred_dict = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"])

        if cred_dict and "private_key" in cred_dict:
            cred_dict["private_key"] = cred_dict["private_key"].replace("\\n", "\n")

        if cred_dict:
            cred = credentials.Certificate(cred_dict)
            firebase_admin.initialize_app(cred)
            return firestore.client()
    except Exception as exc:
        st.warning(f"No se pudo conectar a Firestore ({exc}). Se usará respaldo local.")
    return None


def doc_id_usuario(correo: str) -> str:
    return hashlib.sha256(correo.lower().strip().encode("utf-8")).hexdigest()


def cargar_usuarios() -> dict:
    db = obtener_db_firestore()
    if db is not None:
        try:
            usuarios = {}
            for doc in db.collection("usuarios_auth").stream():
                data = doc.to_dict() or {}
                correo = str(data.get("correo", "")).lower().strip()
                if correo:
                    usuarios[correo] = data
            return usuarios
        except Exception:
            pass

    if os.path.exists(ARCH_USUARIOS):
        try:
            with open(ARCH_USUARIOS, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def registrar_usuario_db(correo: str, nombre: str, password_plano: str):
    correo_limpio = correo.lower().strip()
    registro = {
        "correo": correo_limpio,
        "nombre": nombre.strip(),
        "password_hash": hash_password_seguro(password_plano),
        "creado": ahora_local_str(),
    }
    db = obtener_db_firestore()
    if db is not None:
        db.collection("usuarios_auth").document(doc_id_usuario(correo_limpio)).set(registro, merge=True)
        return

    usuarios = cargar_usuarios()
    usuarios[correo_limpio] = registro
    with open(ARCH_USUARIOS, "w", encoding="utf-8") as f:
        json.dump(usuarios, f, ensure_ascii=False, indent=4)


def archivo_usuario_local(correo: str) -> str:
    limpio = "".join(c for c in correo.lower().strip() if c.isalnum() or c in ("@", ".", "_"))
    limpio = limpio.replace("@", "_at_").replace(".", "_")
    return f"datos_user_{limpio}.json"


def cargar_datos_usuario(correo: str, nombre_defecto: str = "Usuario") -> dict:
    base = {
        "usuario": nombre_defecto,
        "ingreso_base": 300.0,
        "porcentaje_gasto": 80.0,
        "modo_ahorro": "Porcentaje (%)",
        "ahorro_fijo_mensual": 60.0,
        "iva_pct": 15.0,
        "extras_al_ahorro": True,
        "zona_horaria": ZONA_DEFECTO,
        "tarjetas": tarjetas_por_defecto(),
        "gastos": [],
        "ingresos": [],
        "prestamos": [],
    }
    db = obtener_db_firestore()
    if db is not None and correo:
        try:
            snap = db.collection("perfiles_financieros").document(doc_id_usuario(correo)).get()
            if snap.exists:
                data = snap.to_dict() or {}
                base["usuario"] = str(data.get("usuario", nombre_defecto))
                base["ingreso_base"] = float(data.get("ingreso_base", 300.0))
                base["porcentaje_gasto"] = float(data.get("porcentaje_gasto", 80.0))
                base["modo_ahorro"] = str(data.get("modo_ahorro", "Porcentaje (%)"))
                base["ahorro_fijo_mensual"] = float(data.get("ahorro_fijo_mensual", 60.0))
                base["iva_pct"] = float(data.get("iva_pct", 15.0))
                base["extras_al_ahorro"] = bool(data.get("extras_al_ahorro", True))
                base["zona_horaria"] = str(data.get("zona_horaria", ZONA_DEFECTO))
                tarjetas_guardadas = data.get("tarjetas")
                if isinstance(tarjetas_guardadas, list) and len(tarjetas_guardadas) > 0:
                    base["tarjetas"] = tarjetas_guardadas
                base["gastos"] = data.get("gastos", [])
                base["ingresos"] = data.get("ingresos", [])
                base["prestamos"] = data.get("prestamos", [])
                return base
        except Exception:
            pass

    ruta = archivo_usuario_local(correo)
    ruta_leer = ruta if os.path.exists(ruta) else ("finanzas_datos.json" if os.path.exists("finanzas_datos.json") else "")
    if ruta_leer:
        try:
            with open(ruta_leer, "r", encoding="utf-8") as f:
                data = json.load(f)
                base["usuario"] = str(data.get("usuario", nombre_defecto))
                base["ingreso_base"] = float(data.get("ingreso_base", 300.0))
                base["porcentaje_gasto"] = float(data.get("porcentaje_gasto", 80.0))
                base["modo_ahorro"] = str(data.get("modo_ahorro", "Porcentaje (%)"))
                base["ahorro_fijo_mensual"] = float(data.get("ahorro_fijo_mensual", 60.0))
                base["iva_pct"] = float(data.get("iva_pct", 15.0))
                base["extras_al_ahorro"] = bool(data.get("extras_al_ahorro", True))
                base["zona_horaria"] = str(data.get("zona_horaria", ZONA_DEFECTO))
                tarjetas_guardadas = data.get("tarjetas")
                if isinstance(tarjetas_guardadas, list) and len(tarjetas_guardadas) > 0:
                    base["tarjetas"] = tarjetas_guardadas
                base["gastos"] = data.get("gastos", [])
                base["ingresos"] = data.get("ingresos", [])
                base["prestamos"] = data.get("prestamos", [])
        except Exception:
            pass
    return base


def guardar_datos():
    correo = st.session_state.get("usuario_correo", "")
    if not correo:
        return
    payload = {
        "correo": correo.lower().strip(),
        "usuario": st.session_state["usuario"],
        "ingreso_base": st.session_state["ingreso_base"],
        "porcentaje_gasto": st.session_state["porcentaje_gasto"],
        "modo_ahorro": st.session_state.get("modo_ahorro", "Porcentaje (%)"),
        "ahorro_fijo_mensual": float(st.session_state.get("ahorro_fijo_mensual", 60.0)),
        "iva_pct": float(st.session_state.get("iva_pct", 15.0)),
        "extras_al_ahorro": st.session_state["extras_al_ahorro"],
        "zona_horaria": st.session_state.get("zona_horaria", ZONA_DEFECTO),
        "tarjetas": st.session_state["tarjetas"],
        "gastos": st.session_state["gastos"],
        "ingresos": st.session_state["ingresos"],
        "prestamos": st.session_state["prestamos"],
        "actualizado": ahora_local_str(),
    }
    db = obtener_db_firestore()
    if db is not None:
        try:
            db.collection("perfiles_financieros").document(doc_id_usuario(correo)).set(payload, merge=True)
            return
        except Exception as exc:
            st.warning(f"No se pudo guardar en Firestore ({exc}). Guardando respaldo local.")

    with open(archivo_usuario_local(correo), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)


# ---------------------------------------------------------
# PWA PARA INSTALAR COMO APP EN ANDROID / IPHONE
# ---------------------------------------------------------
def inyectar_pwa_movil():
    icono_b64 = ""
    mime_icono = "image/png"
    for ruta in [
        "capu_normal.jpeg",
        "assets/capu_normal.jpeg",
        "capu_caminando.png",
        "assets/capu_caminando.png",
    ]:
        if os.path.exists(ruta):
            ext = os.path.splitext(ruta)[1].lower()
            mime_icono = "image/png" if ext == ".png" else "image/jpeg"
            with open(ruta, "rb") as f:
                icono_b64 = base64.b64encode(f.read()).decode("utf-8")
            break

    manifest = {
        "name": "FinanzaPro — Control Financiero",
        "short_name": "FinanzaPro",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#ffffff",
        "orientation": "portrait",
    }
    if icono_b64:
        manifest["icons"] = [
            {
                "src": f"data:{mime_icono};base64,{icono_b64}",
                "sizes": "512x512",
                "type": mime_icono,
            }
        ]

    manifest_b64 = base64.b64encode(json.dumps(manifest).encode("utf-8")).decode("utf-8")
    icon_link = (
        f"const lIcon = doc.createElement('link'); lIcon.rel = 'apple-touch-icon'; "
        f"lIcon.href = 'data:{mime_icono};base64,{icono_b64}'; doc.head.appendChild(lIcon);"
        if icono_b64
        else ""
    )

    components.html(
        f"""
        <script>
        (function() {{
            const doc = window.parent.document;
            if (!doc.querySelector('link[rel="manifest"]')) {{
                const m = doc.createElement('link');
                m.rel = 'manifest';
                m.href = 'data:application/manifest+json;base64,{manifest_b64}';
                doc.head.appendChild(m);

                const metaTheme = doc.createElement('meta');
                metaTheme.name = 'theme-color';
                metaTheme.content = '#ffffff';
                doc.head.appendChild(metaTheme);

                const metaCap = doc.createElement('meta');
                metaCap.name = 'mobile-web-app-capable';
                metaCap.content = 'yes';
                doc.head.appendChild(metaCap);
                {icon_link}
            }}
        }})();
        </script>
        """,
        height=0,
    )


inyectar_pwa_movil()

st.markdown(
    """
    <style>
    @media (max-width: 768px) {
        .block-container {
            padding-top: 1.1rem !important;
            padding-left: 0.75rem !important;
            padding-right: 0.75rem !important;
        }
        div[data-testid="stMetricValue"] {
            font-size: 1.35rem !important;
        }
        button[kind="primary"], button[kind="secondary"] {
            min-height: 44px !important;
        }
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------
# PANTALLA DE INICIO CON FONDO DE CAPU ("fondo inicio.jpeg") + LOGIN / REGISTRO
# ---------------------------------------------------------
if "autenticado" not in st.session_state:
    st.session_state["autenticado"] = False
if "usuario_correo" not in st.session_state:
    st.session_state["usuario_correo"] = ""
if "zona_horaria" not in st.session_state:
    st.session_state["zona_horaria"] = ZONA_DEFECTO

if not st.session_state["autenticado"]:
    fondo_uri = cargar_fondo_inicio_uri()
    bg_css = (
        f'background-image: linear-gradient(180deg, rgba(11, 18, 32, 0.62) 0%, rgba(11, 18, 32, 0.42) 48%, rgba(11, 18, 32, 0.86) 100%), url("{fondo_uri}");'
        if fondo_uri
        else "background: linear-gradient(135deg, #0d1c32 0%, #1e3a5f 55%, #78350f 100%);"
    )

    st.markdown(
        f"""
        <style>
        header[data-testid="stHeader"] {{
            background: transparent !important;
        }}
        .stApp {{
            {bg_css}
            background-size: cover !important;
            background-position: center center !important;
            background-attachment: fixed !important;
            background-repeat: no-repeat !important;
        }}
        .block-container {{
            max-width: 1120px !important;
            padding-top: 1.4rem !important;
            padding-bottom: 2.5rem !important;
        }}
        .capu-topbar {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            padding: 10px 18px;
            border-radius: 999px;
            background: rgba(15, 23, 42, 0.45);
            backdrop-filter: blur(10px);
            -webkit-backdrop-filter: blur(10px);
            border: 1px solid rgba(255, 255, 255, 0.18);
            color: #ffffff;
            margin-bottom: 1.6rem;
        }}
        .capu-topbar-brand {{
            display: flex;
            align-items: center;
            gap: 10px;
            font-weight: 700;
            font-size: 1.02rem;
            letter-spacing: 0.02em;
        }}
        .capu-topbar-links {{
            display: flex;
            gap: 18px;
            font-size: 0.85rem;
            color: rgba(255, 255, 255, 0.85);
        }}
        .capu-topbar-pill {{
            background: #4f6ef7;
            color: #ffffff;
            padding: 5px 14px;
            border-radius: 999px;
            font-size: 0.8rem;
            font-weight: 600;
        }}
        .capu-hero-box {{
            text-align: center;
            color: #ffffff;
            padding: 0.8rem 1rem 1.4rem 1rem;
            max-width: 780px;
            margin: 0 auto;
        }}
        .capu-hero-title {{
            font-size: clamp(2.1rem, 4.6vw, 3.35rem);
            font-weight: 800;
            line-height: 1.12;
            letter-spacing: -0.02em;
            color: #ffffff;
            text-shadow: 0 4px 22px rgba(0, 0, 0, 0.55);
            margin-bottom: 0.75rem;
        }}
        .capu-hero-subtitle {{
            font-size: clamp(1rem, 1.8vw, 1.18rem);
            line-height: 1.55;
            color: rgba(255, 255, 255, 0.94);
            text-shadow: 0 2px 12px rgba(0, 0, 0, 0.55);
            margin: 0 auto;
        }}
        div[data-testid="stTabs"] {{
            background: rgba(15, 23, 42, 0.72);
            backdrop-filter: blur(14px);
            -webkit-backdrop-filter: blur(14px);
            border: 1px solid rgba(255, 255, 255, 0.2);
            border-radius: 20px;
            padding: 1.25rem 1.4rem 1.4rem 1.4rem;
            box-shadow: 0 18px 45px rgba(0, 0, 0, 0.45);
        }}
        div[data-testid="stTabs"] button[role="tab"] {{
            color: rgba(255, 255, 255, 0.9) !important;
            font-weight: 600 !important;
        }}
        div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] {{
            color: #ffffff !important;
        }}
        div[data-testid="stForm"] {{
            border: none !important;
            padding: 0.25rem 0 0 0 !important;
        }}
        div[data-testid="stForm"] label,
        div[data-testid="stForm"] p {{
            color: #f8fafc !important;
        }}
        .capu-install-note {{
            text-align: center;
            color: rgba(255, 255, 255, 0.88);
            font-size: 0.85rem;
            margin-top: 1rem;
            text-shadow: 0 1px 6px rgba(0, 0, 0, 0.5);
        }}
        @media (max-width: 768px) {{
            .capu-topbar-links {{
                display: none;
            }}
        }}
        </style>

        <div class="capu-topbar">
            <div class="capu-topbar-brand"><span>FINANZAPRO · CAPU</span></div>
            <div class="capu-topbar-links">
                <span>Topes y Ahorro</span>
                <span>Tarjetas y Cuotas</span>
                <span>Impuestos</span>
                <span>Préstamos</span>
            </div>
            <div class="capu-topbar-pill">Acceso Seguro</div>
        </div>

        <div class="capu-hero-box">
            <h1 class="capu-hero-title">Control financiero con Capu</h1>
            <p class="capu-hero-subtitle">
                Organiza tus ingresos, tope mensual y quincenal, metas de ahorro, cuotas diferidas, impuestos y préstamos en un solo lugar.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    _, col_auth, _ = st.columns([1, 1.55, 1])
    with col_auth:
        tab_login, tab_registro = st.tabs(["Iniciar Sesión", "Crear Cuenta"])
        usuarios_db = cargar_usuarios()

        with tab_login:
            with st.form("form_login", clear_on_submit=False):
                login_correo = st.text_input("Correo electrónico:", placeholder="tu@correo.com").lower().strip()
                login_pass = st.text_input("Contraseña:", type="password")
                btn_login = st.form_submit_button("Entrar a mi cuenta", type="primary", use_container_width=True)

            if btn_login:
                user_reg = usuarios_db.get(login_correo)
                pass_guardada = (
                    user_reg.get("password_hash")
                    or user_reg.get("password")
                    or ""
                ) if user_reg else ""
                if user_reg and verificar_password_seguro(login_pass, pass_guardada):
                    st.session_state["autenticado"] = True
                    st.session_state["usuario_correo"] = login_correo
                    datos_u = cargar_datos_usuario(login_correo, user_reg.get("nombre", "Usuario"))
                    st.session_state["usuario"] = datos_u["usuario"]
                    st.session_state["ingreso_base"] = datos_u["ingreso_base"]
                    st.session_state["porcentaje_gasto"] = datos_u["porcentaje_gasto"]
                    st.session_state["modo_ahorro"] = datos_u["modo_ahorro"]
                    st.session_state["ahorro_fijo_mensual"] = datos_u["ahorro_fijo_mensual"]
                    st.session_state["iva_pct"] = datos_u["iva_pct"]
                    st.session_state["extras_al_ahorro"] = datos_u["extras_al_ahorro"]
                    st.session_state["zona_horaria"] = datos_u["zona_horaria"]
                    st.session_state["tarjetas"] = datos_u["tarjetas"]
                    st.session_state["gastos"] = datos_u["gastos"]
                    st.session_state["ingresos"] = datos_u["ingresos"]
                    st.session_state["prestamos"] = datos_u["prestamos"]
                    st.session_state["datos_cargados"] = True
                    st.rerun()
                else:
                    st.error("Correo o contraseña incorrectos.")

        with tab_registro:
            with st.form("form_registro", clear_on_submit=False):
                reg_nombre = st.text_input("Nombre o alias:", placeholder="Ej. Jose Machado")
                reg_correo = st.text_input("Correo electrónico:", placeholder="tu@correo.com").lower().strip()
                reg_pass = st.text_input("Crea una contraseña (mín. 4 caracteres):", type="password")
                reg_pass_2 = st.text_input("Repite tu contraseña:", type="password")
                btn_reg = st.form_submit_button("Crear Cuenta y Entrar", type="primary", use_container_width=True)

            if btn_reg:
                if not reg_nombre.strip() or "@" not in reg_correo or len(reg_pass) < 4:
                    st.error("Ingresa tu nombre, un correo válido y una contraseña de al menos 4 caracteres.")
                elif reg_pass != reg_pass_2:
                    st.error("Las contraseñas no coinciden.")
                elif reg_correo in usuarios_db:
                    st.error("Ese correo ya está registrado. Inicia sesión en la pestaña anterior.")
                else:
                    registrar_usuario_db(reg_correo, reg_nombre.strip(), reg_pass)
                    st.session_state["autenticado"] = True
                    st.session_state["usuario_correo"] = reg_correo
                    st.session_state["usuario"] = reg_nombre.strip()
                    st.session_state["ingreso_base"] = 300.0
                    st.session_state["porcentaje_gasto"] = 80.0
                    st.session_state["modo_ahorro"] = "Porcentaje (%)"
                    st.session_state["ahorro_fijo_mensual"] = 60.0
                    st.session_state["iva_pct"] = 15.0
                    st.session_state["extras_al_ahorro"] = True
                    st.session_state["zona_horaria"] = ZONA_DEFECTO
                    st.session_state["tarjetas"] = tarjetas_por_defecto()
                    st.session_state["gastos"] = []
                    st.session_state["ingresos"] = []
                    st.session_state["prestamos"] = []
                    st.session_state["datos_cargados"] = True
                    guardar_datos()
                    st.success("Cuenta creada. Cargando tu panel...")
                    st.rerun()

        st.markdown(
            '<div class="capu-install-note"><b>Instalar como App:</b> Abre en Chrome (Android) o Safari (iPhone) y elige <b>Agregar a pantalla de inicio</b>.</div>',
            unsafe_allow_html=True,
        )

    st.stop()


# ---------------------------------------------------------
# GESTOS, IMÁGENES/GIFS, DESGLOSE IA Y BURBUJA DE CAPU
# ---------------------------------------------------------
RUTAS_GESTOS_CAPU = {
    "caminando": [
        "capu_caminando.gif", "assets/capu_caminando.gif",
        "capu_caminando.png", "capu_normal.jpeg", "assets/capu_normal.jpeg",
    ],
    "hablando": [
        "capu_hablando.gif", "assets/capu_hablando.gif",
        "capu_hablando.png", "capu_hablando.jpeg", "assets/capu_hablando.jpeg",
    ],
    "curioso": [
        "capu_curioso.gif", "assets/capu_curioso.gif",
        "capu_curioso.png", "capu_normal.jpeg", "assets/capu_normal.jpeg",
    ],
    "molesto": [
        "capu_molesto.gif", "assets/capu_molesto.gif",
        "capu_molesto.png", "capu_alerta.jpeg", "assets/capu_alerta.jpeg",
    ],
}


def buscar_medio_capu(gesto: str):
    candidatos = RUTAS_GESTOS_CAPU.get(gesto, []) + RUTAS_GESTOS_CAPU["caminando"]
    for ruta in candidatos:
        if os.path.exists(ruta):
            ext = os.path.splitext(ruta)[1].lower()
            es_gif = ext == ".gif"
            mime = (
                "image/gif"
                if es_gif
                else ("image/png" if ext == ".png" else "image/jpeg")
            )
            with open(ruta, "rb") as f:
                uri = f"data:{mime};base64," + base64.b64encode(f.read()).decode("utf-8")
            return uri, es_gif
    return "", False


def resolver_gesto_capu(
    pregunta: str,
    disponible_mes: float,
    total_gastos_mes: float,
    ingresos_mes_val: float,
    alerta_tarjeta: bool = False,
    gesto_gemini: str = "",
) -> str:
    if disponible_mes < 0 or alerta_tarjeta:
        return "molesto"

    g_gem = normalizar_texto(gesto_gemini)
    if g_gem in ("caminando", "hablando", "curioso", "molesto"):
        return g_gem

    p = normalizar_texto(pregunta)
    if p:
        palabras_molesto = ["pasado", "excedi", "deuda", "error", "mal", "caro", "problema", "alerta"]
        palabras_curioso = ["cuanto", "como", "que pasa", "iva", "solca", "cuota", "ahorrar", "alcanza", "puedo", "tarjeta", "corte", "prestamo"]
        if any(w in p for w in palabras_molesto):
            return "molesto"
        if any(w in p for w in palabras_curioso):
            return "curioso"
        return "hablando"

    if total_gastos_mes > 0 or ingresos_mes_val > 0:
        return "hablando"
    return "caminando"


def _respuesta_local_respaldo(pregunta: str, contexto: dict) -> str:
    p = normalizar_texto(pregunta)
    mes = contexto["mes_nombre"]
    gastos = contexto["total_gastos_mes"]
    limite = contexto["limite_gasto_mensual"]
    disp = contexto["disponible_mes"]
    quincena = contexto["limite_gasto_quincenal"]
    ahorro = contexto["ahorro_proyectado_mes"]
    iva = contexto["total_iva_mes"]
    solca = contexto["total_solca_mes"]
    iva_pct = contexto["iva_pct"]

    if "prestamo" in p or "debo" in p or "deben" in p:
        return (
            f"¡Miau! En préstamos tienes ${contexto['prestamos_por_cobrar']:,.2f} pendientes por cobrar "
            f"y ${contexto['prestamos_por_pagar']:,.2f} pendientes por pagar."
        )
    if "tarjeta" in p or "corte" in p or "maximo" in p:
        resumen_t = ", ".join(
            f"{t['nombre']} (usado ${t['consumo_actual']:,.2f} / máx ${t['maximo_pagar']:,.2f}, corte día {t['dia_corte']})"
            for t in contexto["tarjetas_detalle"]
        )
        return f"¡Miau! Estado de tus tarjetas en {mes}: {resumen_t or 'sin tarjetas configuradas'}."
    if "quincena" in p or "quincenal" in p:
        return (
            f"¡Miau! En {mes} tu tope quincenal de gasto es ${quincena:,.2f} "
            f"(sobre un límite mensual de ${limite:,.2f}). Te quedan ${disp:,.2f} disponibles en el mes."
        )
    if "iva" in p or "solca" in p:
        return (
            f"¡Miau! En {mes} llevas ${iva:,.2f} acumulados en IVA ({iva_pct:g}%) y "
            f"${solca:,.2f} en SOLCA (0.5%) dentro de tus ${gastos:,.2f} de gastos."
        )
    if "ahorr" in p or "extra" in p:
        return (
            f"¡Miau! Tu meta de ahorro proyectada para {mes} es ${ahorro:,.2f}, "
            f"incluyendo tus trabajos extras (${contexto['extras_mes']:,.2f})."
        )
    if disp < 0:
        return (
            f"¡Miau! Ojo en {mes}: llevas ${gastos:,.2f} en gastos y superaste tu cupo "
            f"de ${limite:,.2f} por ${abs(disp):,.2f}. Toca frenar compras no urgentes."
        )
    return (
        f"¡Miau! En {mes} llevas ${gastos:,.2f} de gastos, te quedan ${disp:,.2f} "
        f"disponibles de tu cupo (${limite:,.2f}) y vas con ${ahorro:,.2f} de ahorro proyectado."
    )


def responder_consulta_capu(pregunta: str, contexto: dict):
    api_key = obtener_api_key_gemini()
    if not genai or not types or not api_key:
        texto_fb = _respuesta_local_respaldo(pregunta, contexto)
        gesto_fb = resolver_gesto_capu(
            pregunta,
            contexto["disponible_mes"],
            contexto["total_gastos_mes"],
            contexto["total_ingresos_mes"],
            contexto["alerta_tarjeta"],
        )
        return texto_fb, gesto_fb

    detalle_tarjetas_txt = "\n".join(
        f"  * {t['nombre']}: usado ${t['consumo_actual']:,.2f} de máximo ${t['maximo_pagar']:,.2f} "
        f"(corte día {t['dia_corte']}, pago día {t['dia_pago']})"
        for t in contexto["tarjetas_detalle"]
    ) or "  * Ninguna configurada"

    prompt_usuario = (
        f"Datos financieros de {contexto['usuario']} en {contexto['mes_nombre']} {contexto['anio_sel']}:\n"
        f"- Ingreso base mensual: ${contexto['ingreso_base']:,.2f}\n"
        f"- Total ingresos del mes (base + registrados): ${contexto['total_ingresos_mes']:,.2f}\n"
        f"- Trabajos extras del mes: ${contexto['extras_mes']:,.2f}\n"
        f"- Límite de gasto mensual: ${contexto['limite_gasto_mensual']:,.2f}\n"
        f"- Límite de gasto quincenal: ${contexto['limite_gasto_quincenal']:,.2f}\n"
        f"- Gastos proyectados del mes: ${contexto['total_gastos_mes']:,.2f}\n"
        f"- Disponible del cupo mensual: ${contexto['disponible_mes']:,.2f}\n"
        f"- Balance neto (Ingresos - Gastos): ${contexto['balance_neto']:,.2f}\n"
        f"- Meta de ahorro proyectada: ${contexto['ahorro_proyectado_mes']:,.2f}\n"
        f"- IVA ({contexto['iva_pct']:g}%) acumulado: ${contexto['total_iva_mes']:,.2f}\n"
        f"- SOLCA (0.5%) acumulado: ${contexto['total_solca_mes']:,.2f}\n"
        f"- Préstamos pendientes por cobrar (que presté): ${contexto['prestamos_por_cobrar']:,.2f}\n"
        f"- Préstamos pendientes por pagar (que recibí): ${contexto['prestamos_por_pagar']:,.2f}\n"
        f"- Tarjetas de crédito:\n{detalle_tarjetas_txt}\n\n"
        f"Pregunta del usuario: {pregunta}"
    )

    instruccion_sistema = (
        "Eres Capu, un gato siamés asistente de control financiero personal en FinanzaPro. "
        "Responde en español, de forma clara, cercana y práctica, basándote en los números, préstamos y tarjetas entregados. "
        "No des asesoría financiera profesional certificada ni prometas rendimientos. "
        "Devuelve ÚNICAMENTE un JSON válido con dos claves: "
        '{"gesto": "hablando|curioso|molesto", "respuesta": "texto breve para la burbuja empezando con ¡Miau!"}'
    )

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=MODELO_GEMINI,
            contents=prompt_usuario,
            config=types.GenerateContentConfig(
                system_instruction=instruccion_sistema,
                temperature=0.4,
                response_mime_type="application/json",
            ),
        )
        raw_text = (response.text or "").strip()
        data = json.loads(raw_text)
        respuesta_txt = str(data.get("respuesta", "")).strip() or raw_text
        gesto_txt = normalizar_texto(data.get("gesto", "hablando"))
        if gesto_txt not in ("caminando", "hablando", "curioso", "molesto"):
            gesto_txt = resolver_gesto_capu(
                pregunta,
                contexto["disponible_mes"],
                contexto["total_gastos_mes"],
                contexto["total_ingresos_mes"],
                contexto["alerta_tarjeta"],
            )
        return respuesta_txt, gesto_txt
    except Exception:
        texto_fb = _respuesta_local_respaldo(pregunta, contexto)
        gesto_fb = resolver_gesto_capu(
            pregunta,
            contexto["disponible_mes"],
            contexto["total_gastos_mes"],
            contexto["total_ingresos_mes"],
            contexto["alerta_tarjeta"],
        )
        return texto_fb, gesto_fb


def interpretar_dictado_gasto(frase: str, tarjetas_lista: list, meses_lista: list, iva_pct: float) -> dict:
    texto = (frase or "").strip()
    norm = normalizar_texto(texto)
    etq_sumar_iva = f"Sumar IVA ({iva_pct:g}%)"

    montos = re.findall(r"\d+(?:[.,]\d{1,2})?", texto.replace("$", ""))
    monto_val = 0.0
    if montos:
        try:
            monto_val = float(montos[0].replace(",", "."))
        except Exception:
            monto_val = 0.0

    cuotas_val = 1
    m_cuotas = re.search(r"(?:a\s+|en\s+|de\s+)?(\d{1,3})\s*(?:meses|cuotas|plazos)", norm)
    if m_cuotas:
        cuotas_val = max(1, min(120, int(m_cuotas.group(1))))

    medio_elegido = "Efectivo / Transferencia"
    for t in tarjetas_lista:
        if normalizar_texto(t.get("nombre", "")) and normalizar_texto(t["nombre"]) in norm:
            medio_elegido = f"{t['nombre']} (Corte día {t['dia_corte']})"
            break
    if medio_elegido == "Efectivo / Transferencia" and (
        "recurrente" in norm or "netflix" in norm or "suscripcion" in norm
    ):
        medio_elegido = "Pago Recurrente Mensual"

    iva_sugerido = "Sin IVA / Exento"
    if "iva" in norm:
        iva_sugerido = "Ya incluye IVA" if "con iva" in norm or "incluye iva" in norm else etq_sumar_iva

    concepto_limpio = re.sub(
        r"\b(capu|capuchino|hoy|hice|una|compra|gaste|pague|en|por|de|a|meses|cuotas|diferido|con|la|tarjeta|dolares|usd|iva|incluye|mas|sin)\b",
        " ",
        norm,
    )
    concepto_limpio = re.sub(r"\d+(?:[.,]\d{1,2})?", " ", concepto_limpio)
    concepto_limpio = " ".join(concepto_limpio.split()).title() or "Compra registrada"

    api_key = obtener_api_key_gemini()
    if genai and types and api_key and texto:
        nombres_t = [t.get("nombre", "") for t in tarjetas_lista]
        prompt = (
            f"Texto de compra escrito por el usuario: '{texto}'\n"
            f"Tarjetas disponibles: {nombres_t}\n"
            f"Meses válidos: {meses_lista}\n"
            "Desglosa el texto para rellenar el formulario de gastos y devuelve ÚNICAMENTE JSON válido con estas claves:\n"
            '{"concepto": "texto limpio del lugar o producto", "monto": 0.0, "cuotas": 1, '
            '"es_recurrente": false, "tarjeta_o_medio": "nombre exacto de tarjeta o Efectivo", '
            f'"iva": "Sin IVA / Exento | Ya incluye IVA | {etq_sumar_iva}"}}'
        )
        try:
            client = genai.Client(api_key=api_key)
            resp = client.models.generate_content(
                model=MODELO_GEMINI,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    response_mime_type="application/json",
                ),
            )
            parsed = json.loads((resp.text or "{}").strip())
            if parsed.get("concepto"):
                concepto_limpio = str(parsed["concepto"]).strip()
            if parsed.get("monto") is not None:
                monto_val = max(0.0, float(parsed["monto"]))
            if parsed.get("cuotas") is not None:
                cuotas_val = max(1, min(120, int(parsed["cuotas"])))
            t_sug = normalizar_texto(parsed.get("tarjeta_o_medio", ""))
            for t in tarjetas_lista:
                if normalizar_texto(t.get("nombre", "")) in t_sug or t_sug in normalizar_texto(t.get("nombre", "")):
                    medio_elegido = f"{t['nombre']} (Corte día {t['dia_corte']})"
                    break
            if bool(parsed.get("es_recurrente", False)):
                medio_elegido = "Pago Recurrente Mensual"
            iva_gem = str(parsed.get("iva", "")).strip()
            if iva_gem in ("Sin IVA / Exento", "Ya incluye IVA", etq_sumar_iva):
                iva_sugerido = iva_gem
        except Exception:
            pass

    return {
        "texto_original": texto,
        "concepto": concepto_limpio,
        "monto": round(monto_val, 2),
        "cuotas": cuotas_val,
        "medio_pago": medio_elegido,
        "iva": iva_sugerido,
    }


def calcular_avisos_y_cuotas_finales(
    gastos_lista: list,
    tarjetas_lista: list,
    prestamos_lista: list,
    meses_lista: list,
    hoy: date,
):
    avisos = []

    # 1. Avisos individuales por tarjeta (corte y límite de pago)
    for t in tarjetas_lista:
        nombre_t = t.get("nombre", "Tarjeta")
        dia_corte = int(t.get("dia_corte", 19))
        dia_pago = int(t.get("dia_pago", 10))
        dias_aviso = int(t.get("dias_aviso", 4))

        dif_corte = (dia_corte - hoy.day + 31) % 31
        dif_pago = (dia_pago - hoy.day + 31) % 31

        if 0 <= dif_corte <= dias_aviso:
            etq = "hoy" if dif_corte == 0 else f"en {dif_corte} día(s)"
            avisos.append(
                f"El día {dia_corte} es el corte de tu tarjeta **{nombre_t}** ({etq})."
            )
        if 0 <= dif_pago <= dias_aviso:
            etq = "hoy" if dif_pago == 0 else f"en {dif_pago} día(s)"
            avisos.append(
                f"El día {dia_pago} es el límite de pago de **{nombre_t}** ({etq})."
            )

    # 2. Avisos individuales por préstamo pendiente
    for pr in prestamos_lista:
        pend = max(0.0, float(pr.get("Monto_Total", 0.0)) - float(pr.get("Monto_Pagado", 0.0)))
        if pr.get("Pagado") or pend <= 0.009:
            continue
        fecha_p_str = pr.get("Fecha", "")
        dias_aviso_p = int(pr.get("Dias_Aviso", 4))
        if fecha_p_str:
            try:
                f_p = datetime.strptime(fecha_p_str, "%Y-%m-%d").date()
                dif_p = (f_p - hoy).days
                if 0 <= dif_p <= dias_aviso_p:
                    etq = "hoy" if dif_p == 0 else f"en {dif_p} día(s)"
                    avisos.append(
                        f"Préstamo (**{pr.get('Persona', '')}**): vence {etq} ({fecha_p_str}) — pendiente **${pend:,.2f}**."
                    )
            except Exception:
                pass

    resumen_cuotas = []
    for g in gastos_lista:
        ctot = int(g.get("Cuotas Totales", 1))
        cact = int(g.get("Cuota Actual", 1))
        if ctot > 1:
            restantes = max(0, ctot - cact)
            fecha_str = g.get("fecha_inicio") or ""
            fin_txt = ""
            if fecha_str:
                try:
                    f_ini = datetime.strptime(fecha_str, "%Y-%m-%d").date()
                    delta_fin = (ctot - cact) + ((hoy.year - f_ini.year) * 12 + (hoy.month - f_ini.month))
                    an_fin, ms_fin = sumar_meses(hoy.year, hoy.month, max(0, delta_fin))
                    fin_txt = f" — cuota final aprox. en {meses_lista[ms_fin - 1]} {an_fin}"
                except Exception:
                    fin_txt = ""
            resumen_cuotas.append(
                f"**{g.get('Concepto', 'Gasto')}**: cuota {cact}/{ctot} ({restantes} restante(s)){fin_txt}."
            )

    return avisos, resumen_cuotas


def generar_archivo_ics_recordatorios(
    tarjetas_lista: list, prestamos_lista: list, anio: int, mes: int
) -> bytes:
    """
    Genera un archivo .ics con:
    - Cortes y límites de pago MENSUALES (RRULE:FREQ=MONTHLY) de cada tarjeta.
    - Fechas de recordatorio de préstamos pendientes (si tienen fecha).
    """
    hoy = hoy_local()
    lineas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//FinanzaPro//Recordatorios//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    ahora_utc = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")

    def _proxima_fecha_mes(anio_base: int, mes_base: int, dia_cfg: int) -> date:
        dia_safe = max(1, min(31, int(dia_cfg)))
        try:
            f = date(anio_base, mes_base, dia_safe)
        except ValueError:
            sig_a, sig_m = sumar_meses(anio_base, mes_base, 1)
            f = date(sig_a, sig_m, 1) - timedelta(days=1)
        if f < hoy:
            sig_a, sig_m = sumar_meses(anio_base, mes_base, 1)
            try:
                f = date(sig_a, sig_m, dia_safe)
            except ValueError:
                sig_a2, sig_m2 = sumar_meses(sig_a, sig_m, 1)
                f = date(sig_a2, sig_m2, 1) - timedelta(days=1)
        return f

    # 1. Tarjetas (recurrentes cada mes)
    for idx, t in enumerate(tarjetas_lista or []):
        nombre_t = str(t.get("nombre", f"Tarjeta {idx + 1}")).strip()
        dias_aviso = max(0, int(t.get("dias_aviso", 4)))
        trigger = f"-P{dias_aviso}D" if dias_aviso > 0 else "PT9H"

        for tipo, dia_key in [("Corte", "dia_corte"), ("Límite de Pago", "dia_pago")]:
            dia_cfg = int(t.get(dia_key, 1))
            fecha_ev = _proxima_fecha_mes(anio, mes, dia_cfg)
            dt_str = fecha_ev.strftime("%Y%m%d")
            dt_end = (fecha_ev + timedelta(days=1)).strftime("%Y%m%d")
            slug_t = normalizar_texto(nombre_t).replace(" ", "_")
            slug_tipo = normalizar_texto(tipo).replace(" ", "_")
            uid = f"{slug_t}_{slug_tipo}_{idx}@finanzapro"

            lineas.extend([
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{ahora_utc}",
                f"DTSTART;VALUE=DATE:{dt_str}",
                f"DTEND;VALUE=DATE:{dt_end}",
                "RRULE:FREQ=MONTHLY",
                f"SUMMARY:FinanzaPro — {tipo}: {nombre_t}",
                f"DESCRIPTION:El día {dia_cfg} de cada mes es el {tipo.lower()} de tu tarjeta {nombre_t}.",
                "BEGIN:VALARM",
                f"TRIGGER:{trigger}",
                "ACTION:DISPLAY",
                f"DESCRIPTION:Recordatorio {tipo} de {nombre_t}",
                "END:VALARM",
                "END:VEVENT",
            ])

    # 2. Préstamos pendientes
    for idx, pr in enumerate(prestamos_lista or []):
        pend = max(0.0, float(pr.get("Monto_Total", 0.0)) - float(pr.get("Monto_Pagado", 0.0)))
        if pr.get("Pagado") or pend <= 0.009:
            continue
        fecha_p_str = str(pr.get("Fecha", "")).strip()
        dias_aviso_p = max(0, int(pr.get("Dias_Aviso", 4)))
        trigger_p = f"-P{dias_aviso_p}D" if dias_aviso_p > 0 else "PT9H"
        if fecha_p_str:
            try:
                f_p = datetime.strptime(fecha_p_str, "%Y-%m-%d").date()
                dt_str = f_p.strftime("%Y%m%d")
                dt_end = (f_p + timedelta(days=1)).strftime("%Y%m%d")
                pers = str(pr.get("Persona", "Préstamo")).strip()
                uid = f"prestamo_{pr.get('id', idx)}@finanzapro"
                lineas.extend([
                    "BEGIN:VEVENT",
                    f"UID:{uid}",
                    f"DTSTAMP:{ahora_utc}",
                    f"DTSTART;VALUE=DATE:{dt_str}",
                    f"DTEND;VALUE=DATE:{dt_end}",
                    f"SUMMARY:FinanzaPro — Préstamo: {pers} (${pend:,.2f})",
                    f"DESCRIPTION:Vencimiento de préstamo ({pr.get('Tipo', '')}) con {pers}. Pendiente: ${pend:,.2f}.",
                    "BEGIN:VALARM",
                    f"TRIGGER:{trigger_p}",
                    "ACTION:DISPLAY",
                    f"DESCRIPTION:Vence préstamo con {pers}",
                    "END:VALARM",
                    "END:VEVENT",
                ])
            except Exception:
                pass

    lineas.append("END:VCALENDAR")
    return "\r\n".join(lineas).encode("utf-8")


def mostrar_capu_burbuja(mensaje: str, gesto: str = "caminando"):
    img_uri, es_gif = buscar_medio_capu(gesto)

    if es_gif:
        anim_css = "none"
    else:
        anim_css = {
            "caminando": "caminarPaso 2.8s ease-in-out infinite alternate",
            "hablando": "hablarSalto 0.85s ease-in-out infinite",
            "curioso": "curiosoInclinar 1.6s ease-in-out infinite",
            "molesto": "molestoSacudida 0.45s ease-in-out infinite",
        }.get(gesto, "caminarPaso 2.8s ease-in-out infinite alternate")

    color_gesto = {
        "caminando": "#d97706",
        "hablando": "#059669",
        "curioso": "#2563eb",
        "molesto": "#dc2626",
    }.get(gesto, "#d97706")

    html_capu = f"""
    <style>
      *, *::before, *::after {{ box-sizing: border-box; }}
      body {{ margin: 0; padding: 0; background: transparent; }}
      .capu-escenario {{
        display: flex;
        align-items: center;
        gap: 14px;
        padding: 14px 16px;
        background: rgba(255, 255, 255, 0.82);
        backdrop-filter: blur(12px);
        -webkit-backdrop-filter: blur(12px);
        border: 1px solid #e2e8f0;
        border-radius: 16px;
        box-shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
        overflow: hidden;
        font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
      }}
      .capu-carril {{
        width: 110px;
        flex-shrink: 0;
        display: flex;
        align-items: center;
      }}
      .capu-movil {{
        animation: {anim_css};
      }}
      .capu-foto {{
        width: 68px;
        height: 68px;
        border-radius: 50%;
        object-fit: cover;
        border: 2.5px solid {color_gesto};
        background: #f8fafc;
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 26px;
        font-weight: 700;
        color: #0f172a;
        box-shadow: 0 4px 10px rgba(15, 23, 42, 0.08);
      }}
      .capu-burbuja {{
        position: relative;
        flex: 1;
        min-width: 0;
        background: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: 14px;
        padding: 11px 15px;
        color: #0f172a;
        font-size: 14px;
        line-height: 1.45;
        box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
      }}
      .capu-burbuja::before {{
        content: "";
        position: absolute;
        left: -10px;
        top: 18px;
        border-width: 7px 10px 7px 0;
        border-style: solid;
        border-color: transparent #cbd5e1 transparent transparent;
      }}
      .capu-badge {{
        display: inline-block;
        font-size: 10px;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        color: {color_gesto};
        margin-bottom: 3px;
      }}
      @media (max-width: 560px) {{
        .capu-escenario {{
          flex-direction: column;
          align-items: flex-start;
          gap: 10px;
          padding: 12px;
        }}
        .capu-carril {{
          width: 100%;
        }}
        .capu-foto {{
          width: 58px;
          height: 58px;
        }}
        .capu-burbuja {{
          width: 100%;
          font-size: 13.5px;
        }}
        .capu-burbuja::before {{
          display: none;
        }}
      }}
      @keyframes caminarPaso {{
        0%   {{ transform: translateX(0px) translateY(0px); }}
        50%  {{ transform: translateX(18px) translateY(-4px); }}
        100% {{ transform: translateX(34px) translateY(0px); }}
      }}
      @keyframes hablarSalto {{
        0%, 100% {{ transform: translateY(0px) scale(1); }}
        50%      {{ transform: translateY(-6px) scale(1.03); }}
      }}
      @keyframes curiosoInclinar {{
        0%, 100% {{ transform: rotate(0deg) scale(1); }}
        50%      {{ transform: rotate(8deg) scale(1.03); }}
      }}
      @keyframes molestoSacudida {{
        0%, 100% {{ transform: translateX(0px) rotate(0deg); }}
        25%      {{ transform: translateX(-4px) rotate(-3deg); }}
        75%      {{ transform: translateX(4px) rotate(3deg); }}
      }}
    </style>

    <div class="capu-escenario">
      <div class="capu-carril">
        <div class="capu-movil">
          {f'<img class="capu-foto" src="{img_uri}" alt="Capu {gesto}"/>' if img_uri else '<div class="capu-foto">FP</div>'}
        </div>
      </div>
      <div class="capu-burbuja">
        <div class="capu-badge">Asistente Capu · {gesto}</div>
        <div id="capu-texto-animado"></div>
      </div>
    </div>

    <script>
      const texto = {json.dumps(mensaje)};
      const destino = document.getElementById("capu-texto-animado");
      let idx = 0;
      function tipear() {{
        if (idx <= texto.length) {{
          destino.textContent = texto.slice(0, idx);
          idx++;
          setTimeout(tipear, 16);
        }}
      }}
      tipear();
    </script>
    """
    alto_burbuja = max(165, 138 + (len(mensaje) // 55) * 24)
    components.html(html_capu, height=alto_burbuja)


# ---------------------------------------------------------
# GENERADOR DE REPORTE PDF ACTUALIZADO (CON IVA CONFIGURABLE)
# ---------------------------------------------------------
def generar_pdf_reporte(
    usuario: str,
    mes_nombre: str,
    anio_sel: int,
    total_ingresos_mes: float,
    total_gastos_mes: float,
    balance_neto: float,
    limite_gasto_mensual: float,
    disponible_mes: float,
    ahorro_proyectado_mes: float,
    total_iva_mes: float,
    total_solca_mes: float,
    iva_pct: float,
    tarjetas_detalle: list,
    gastos_proyectados: list,
    prestamos_lista: list,
) -> bytes:
    buf_pdf = io.BytesIO()
    pdf = canvas.Canvas(buf_pdf, pagesize=letter)
    ancho, alto = letter
    etq_iva = f"IVA ({iva_pct:g}%)"

    def dibujar_encabezado(pagina_num: int):
        pdf.setFillColor(colors.HexColor("#0d1c32"))
        pdf.rect(0, alto - 68, ancho, 68, fill=1, stroke=0)
        pdf.setFillColor(colors.white)
        pdf.setFont("Helvetica-Bold", 15)
        pdf.drawString(42, alto - 34, f"FinanzaPro — Reporte Financiero ({mes_nombre} {anio_sel})")
        pdf.setFont("Helvetica", 9.5)
        pdf.drawString(
            42,
            alto - 52,
            f"Usuario: {limpiar_texto_pdf(usuario)}  |  Generado: {ahora_local_str()}  |  Pag. {pagina_num}",
        )
        pdf.setFillColor(colors.black)

    pagina = 1
    dibujar_encabezado(pagina)
    y = alto - 92

    pdf.setFillColor(colors.HexColor("#f1f5f9"))
    pdf.roundRect(42, y - 54, ancho - 84, 62, 6, fill=1, stroke=0)
    pdf.setFillColor(colors.HexColor("#0f172a"))
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(54, y - 12, "RESUMEN DEL PERIODO")
    pdf.setFont("Helvetica", 9.5)
    pdf.drawString(
        54,
        y - 28,
        f"Ingresos: ${total_ingresos_mes:,.2f}   |   Gastos: ${total_gastos_mes:,.2f}   |   Balance Neto: ${balance_neto:,.2f}",
    )
    pdf.drawString(
        54,
        y - 44,
        f"Cupo Mensual: ${limite_gasto_mensual:,.2f}   |   Disponible: ${disponible_mes:,.2f}   |   "
        f"Ahorro Meta: ${ahorro_proyectado_mes:,.2f}   |   {etq_iva}: ${total_iva_mes:,.2f}   |   SOLCA: ${total_solca_mes:,.2f}",
    )
    y -= 76

    if tarjetas_detalle:
        pdf.setFont("Helvetica-Bold", 10.5)
        pdf.setFillColor(colors.HexColor("#0d1c32"))
        pdf.drawString(42, y, "ESTADO DE TARJETAS DE CREDITO")
        y -= 14
        pdf.setFont("Helvetica", 9)
        pdf.setFillColor(colors.black)
        for td in tarjetas_detalle:
            if y < 70:
                pdf.showPage()
                pagina += 1
                dibujar_encabezado(pagina)
                y = alto - 90
            nombre_t = limpiar_texto_pdf(td["nombre"])
            pdf.drawString(
                52,
                y,
                f"• {nombre_t}: Usado ${td['consumo_actual']:,.2f} / Max. a pagar ${td['maximo_pagar']:,.2f} "
                f"(Corte dia {td['dia_corte']} | Pago dia {td['dia_pago']})",
            )
            y -= 14
        y -= 8

    if y < 110:
        pdf.showPage()
        pagina += 1
        dibujar_encabezado(pagina)
        y = alto - 90

    pdf.setFont("Helvetica-Bold", 10.5)
    pdf.setFillColor(colors.HexColor("#0d1c32"))
    pdf.drawString(42, y, "DETALLE DE GASTOS Y CUOTAS DEL MES")
    y -= 16

    pdf.setFillColor(colors.HexColor("#e2e8f0"))
    pdf.rect(42, y - 4, ancho - 84, 16, fill=1, stroke=0)
    pdf.setFillColor(colors.HexColor("#0f172a"))
    pdf.setFont("Helvetica-Bold", 8.5)
    pdf.drawString(48, y, "Concepto")
    pdf.drawString(215, y, "Medio de Pago")
    pdf.drawString(365, y, "Cuota")
    pdf.drawString(445, y, "IVA/SOLCA")
    pdf.drawString(515, y, "A Pagar")
    y -= 16
    pdf.setFont("Helvetica", 8.5)

    if gastos_proyectados:
        for gp in gastos_proyectados:
            if y < 65:
                pdf.showPage()
                pagina += 1
                dibujar_encabezado(pagina)
                y = alto - 90
                pdf.setFont("Helvetica", 8.5)
            conc = limpiar_texto_pdf(gp.get("Concepto", ""))[:28]
            med = limpiar_texto_pdf(gp.get("Medio de Pago", ""))[:24]
            cuo = limpiar_texto_pdf(gp.get("Cuota Progreso", ""))[:15]
            imp = float(gp.get("IVA", gp.get("IVA (15%)", 0.0))) + float(gp.get("SOLCA (0.5%)", 0.0))
            pag = float(gp.get("Monto a Pagar", 0.0))

            pdf.drawString(48, y, conc)
            pdf.drawString(215, y, med)
            pdf.drawString(365, y, cuo)
            pdf.drawString(445, y, f"${imp:,.2f}")
            pdf.drawString(515, y, f"${pag:,.2f}")
            pdf.setStrokeColor(colors.HexColor("#e2e8f0"))
            pdf.line(42, y - 4, ancho - 42, y - 4)
            y -= 15

        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawString(410, y - 2, f"TOTAL GASTOS: ${total_gastos_mes:,.2f}")
        y -= 22
    else:
        pdf.drawString(48, y, "Sin gastos registrados en este mes.")
        y -= 20

    if y < 120:
        pdf.showPage()
        pagina += 1
        dibujar_encabezado(pagina)
        y = alto - 90

    pdf.setFont("Helvetica-Bold", 10.5)
    pdf.setFillColor(colors.HexColor("#0d1c32"))
    pdf.drawString(42, y, "REGISTRO DE PRESTAMOS (RECIBIDOS Y OTORGADOS)")
    y -= 16

    if prestamos_lista:
        pdf.setFillColor(colors.HexColor("#e2e8f0"))
        pdf.rect(42, y - 4, ancho - 84, 16, fill=1, stroke=0)
        pdf.setFillColor(colors.HexColor("#0f172a"))
        pdf.setFont("Helvetica-Bold", 8.5)
        pdf.drawString(48, y, "Tipo")
        pdf.drawString(135, y, "Persona / Entidad")
        pdf.drawString(275, y, "Monto Total")
        pdf.drawString(355, y, "Pagado")
        pdf.drawString(425, y, "Pendiente")
        pdf.drawString(495, y, "Estado")
        y -= 16
        pdf.setFont("Helvetica", 8.5)

        for pr in prestamos_lista:
            if y < 65:
                pdf.showPage()
                pagina += 1
                dibujar_encabezado(pagina)
                y = alto - 90
                pdf.setFont("Helvetica", 8.5)

            tipo_p = limpiar_texto_pdf(pr.get("Tipo", ""))[:15]
            pers_p = limpiar_texto_pdf(pr.get("Persona", ""))[:22]
            m_tot = float(pr.get("Monto_Total", 0.0))
            m_pag = float(pr.get("Monto_Pagado", 0.0))
            m_pen = max(0.0, m_tot - m_pag)
            est_p = "Pagado" if (pr.get("Pagado") or m_pen <= 0.009) else "Pendiente"

            pdf.drawString(48, y, tipo_p)
            pdf.drawString(135, y, pers_p)
            pdf.drawString(275, y, f"${m_tot:,.2f}")
            pdf.drawString(355, y, f"${m_pag:,.2f}")
            pdf.drawString(425, y, f"${m_pen:,.2f}")
            pdf.drawString(495, y, est_p)
            pdf.setStrokeColor(colors.HexColor("#e2e8f0"))
            pdf.line(42, y - 4, ancho - 42, y - 4)
            y -= 15
    else:
        pdf.setFont("Helvetica", 8.5)
        pdf.setFillColor(colors.black)
        pdf.drawString(48, y, "Sin prestamos registrados.")

    pdf.save()
    return buf_pdf.getvalue()


# ---------------------------------------------------------
# ESTADO INICIAL DE SESIÓN
# ---------------------------------------------------------
if "datos_cargados" not in st.session_state:
    datos_ini = cargar_datos_usuario(st.session_state["usuario_correo"])
    st.session_state["usuario"] = datos_ini["usuario"]
    st.session_state["ingreso_base"] = datos_ini["ingreso_base"]
    st.session_state["porcentaje_gasto"] = datos_ini["porcentaje_gasto"]
    st.session_state["modo_ahorro"] = datos_ini["modo_ahorro"]
    st.session_state["ahorro_fijo_mensual"] = datos_ini["ahorro_fijo_mensual"]
    st.session_state["iva_pct"] = datos_ini["iva_pct"]
    st.session_state["extras_al_ahorro"] = datos_ini["extras_al_ahorro"]
    st.session_state["zona_horaria"] = datos_ini["zona_horaria"]
    st.session_state["tarjetas"] = datos_ini["tarjetas"]
    st.session_state["gastos"] = datos_ini["gastos"]
    st.session_state["ingresos"] = datos_ini["ingresos"]
    st.session_state["prestamos"] = datos_ini["prestamos"]
    st.session_state["datos_cargados"] = True

for k, v in {
    "prestamos": [],
    "modo_ahorro": "Porcentaje (%)",
    "ahorro_fijo_mensual": 60.0,
    "iva_pct": 15.0,
    "consulta_capu": "",
    "respuesta_capu": "",
    "gesto_gemini": "",
    "borrador_voz": None,
    "voz_frase_input": "",
}.items():
    if k not in st.session_state:
        st.session_state[k] = v


# ---------------------------------------------------------
# TEMA GLOBAL BLANCO PROFESIONAL + PESTAÑAS NÍTIDAS + BOTONES
# ---------------------------------------------------------
st.markdown(
    """
    <style>
    @keyframes slideUpPanel {
        0% {
            opacity: 0;
            transform: translateY(20px);
        }
        100% {
            opacity: 1;
            transform: translateY(0);
        }
    }

    html {
        scroll-behavior: smooth;
    }

    header[data-testid="stHeader"] {
        background-color: rgba(255, 255, 255, 0.85) !important;
        backdrop-filter: blur(10px) !important;
        -webkit-backdrop-filter: blur(10px) !important;
        border-bottom: 1px solid #f1f5f9 !important;
    }

    .stApp,
    [data-testid="stAppViewContainer"],
    [data-testid="stMain"] {
        background-color: #ffffff !important;
        color: #0f172a !important;
    }

    section[data-testid="stSidebar"] {
        background-color: #f8fafc !important;
        border-right: 1px solid #e2e8f0 !important;
    }

    section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] p,
    section[data-testid="stSidebar"] h1,
    section[data-testid="stSidebar"] h2,
    section[data-testid="stSidebar"] h3 {
        color: #0f172a !important;
    }

    .fp-glass-header {
        background: rgba(255, 255, 255, 0.78);
        backdrop-filter: blur(12px);
        -webkit-backdrop-filter: blur(12px);
        border: 1px solid #e2e8f0;
        border-radius: 14px;
        padding: 1.05rem 1.4rem;
        box-shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
        margin-bottom: 0.95rem;
    }

    .fp-glass-title {
        font-size: 1.32rem;
        font-weight: 600;
        letter-spacing: -0.02em;
        color: #0f172a;
        margin: 0 0 0.2rem 0;
    }

    .fp-glass-subtitle {
        font-size: 0.86rem;
        color: #475569;
        margin: 0;
    }

    div[data-testid="stHorizontalBlock"]:first-of-type {
        background: rgba(255, 255, 255, 0.80);
        backdrop-filter: blur(12px);
        -webkit-backdrop-filter: blur(12px);
        border: 1px solid #e2e8f0;
        border-radius: 14px;
        padding: 0.9rem 1.2rem 1.05rem 1.2rem;
        box-shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
        margin-bottom: 1rem;
    }

    .stApp label,
    .stApp h1,
    .stApp h2,
    .stApp h3,
    div[data-testid="stMetricLabel"] p,
    div[data-testid="stMetricLabel"] span,
    div[data-testid="stMetricValue"] div {
        color: #0f172a !important;
    }

    div[data-testid="stMetricDelta"] {
        background-color: #0f172a !important;
        border-radius: 999px !important;
        padding: 3px 10px !important;
    }
    div[data-testid="stMetricDelta"],
    div[data-testid="stMetricDelta"] div,
    div[data-testid="stMetricDelta"] span,
    div[data-testid="stMetricDelta"] p {
        color: #ffffff !important;
    }
    div[data-testid="stMetricDelta"] svg {
        color: #4ade80 !important;
        fill: #4ade80 !important;
    }

    div[data-testid="stAlert"] {
        background-color: #1e1b14 !important;
        border: 1px solid #3f3826 !important;
        border-radius: 12px !important;
    }
    div[data-testid="stAlert"],
    div[data-testid="stAlert"] p,
    div[data-testid="stAlert"] span,
    div[data-testid="stAlert"] strong,
    div[data-testid="stAlert"] div[data-testid="stMarkdownContainer"] p,
    div[data-testid="stAlert"] div[data-testid="stMarkdownContainer"] span {
        color: #ffffff !important;
    }
    div[data-testid="stAlert"] svg {
        fill: #facc15 !important;
        color: #facc15 !important;
    }

    .stApp button[kind="primary"],
    div[data-testid="stFormSubmitButton"] button {
        background-color: #0d1c32 !important;
        border: 1px solid #0d1c32 !important;
        border-radius: 8px !important;
        font-weight: 600 !important;
        opacity: 1 !important;
        box-shadow: 0 2px 6px rgba(13, 28, 50, 0.14) !important;
    }
    .stApp button[kind="primary"] *,
    div[data-testid="stFormSubmitButton"] button * {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        opacity: 1 !important;
    }
    .stApp button[kind="primary"]:hover,
    div[data-testid="stFormSubmitButton"] button:hover {
        background-color: #172e52 !important;
        border-color: #172e52 !important;
    }

    div[data-testid="stMetric"] {
        background: rgba(255, 255, 255, 0.85) !important;
        backdrop-filter: blur(10px) !important;
        border: 1px solid #e2e8f0 !important;
        border-radius: 12px !important;
        padding: 0.9rem 1rem !important;
        box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04) !important;
    }

    .stApp input,
    .stApp textarea,
    .stApp div[data-baseweb="select"] > div {
        background-color: #ffffff !important;
        color: #0f172a !important;
        border: 1px solid #cbd5e1 !important;
        border-radius: 8px !important;
    }

    .stApp input::placeholder,
    .stApp textarea::placeholder {
        color: #64748b !important;
        opacity: 1 !important;
        -webkit-text-fill-color: #64748b !important;
    }

    .stApp input:focus,
    .stApp textarea:focus {
        border-color: #0d1c32 !important;
        box-shadow: 0 0 0 2px rgba(13, 28, 50, 0.1) !important;
    }

    .stApp button[kind="secondary"]:not(div[data-testid="stFormSubmitButton"] button),
    .stApp button[kind="secondary"]:not(div[data-testid="stFormSubmitButton"] button) *,
    div[data-testid="stDownloadButton"] button,
    div[data-testid="stDownloadButton"] button * {
        color: #0f172a !important;
    }
    .stApp button[kind="secondary"]:not(div[data-testid="stFormSubmitButton"] button),
    div[data-testid="stDownloadButton"] button {
        background-color: #ffffff !important;
        border: 1px solid #cbd5e1 !important;
        border-radius: 8px !important;
        font-weight: 500 !important;
    }

    .stApp button[kind="secondary"]:not(div[data-testid="stFormSubmitButton"] button):hover,
    div[data-testid="stDownloadButton"] button:hover {
        background-color: #f8fafc !important;
        border-color: #0d1c32 !important;
    }

    div[data-testid="stTabs"] {
        background: #ffffff !important;
        border: 1px solid #e2e8f0 !important;
        border-radius: 18px !important;
        padding: 1.35rem 1.5rem 1.75rem 1.5rem !important;
        box-shadow: 0 6px 24px rgba(15, 23, 42, 0.05) !important;
        margin-top: 0.75rem !important;
    }

    div[data-testid="stTabs"] div[role="tablist"] {
        display: flex !important;
        flex-wrap: wrap !important;
        gap: 0.5rem !important;
        background-color: #f1f5f9 !important;
        border: 1px solid #e2e8f0 !important;
        border-radius: 12px !important;
        padding: 0.35rem !important;
        border-bottom: none !important;
    }

    div[data-testid="stTabs"] button[role="tab"] {
        background-color: transparent !important;
        border: 1px solid transparent !important;
        border-radius: 9px !important;
        padding: 0.58rem 1.15rem !important;
        margin: 0 !important;
        opacity: 1 !important;
        transition: all 0.2s ease !important;
    }

    div[data-testid="stTabs"] button[role="tab"],
    div[data-testid="stTabs"] button[role="tab"] * {
        color: #334155 !important;
        -webkit-text-fill-color: #334155 !important;
        font-weight: 600 !important;
        font-size: 0.94rem !important;
        opacity: 1 !important;
    }

    div[data-testid="stTabs"] button[role="tab"]:hover {
        background-color: rgba(255, 255, 255, 0.7) !important;
    }

    div[data-testid="stTabs"] button[role="tab"]:hover,
    div[data-testid="stTabs"] button[role="tab"]:hover * {
        color: #0d1c32 !important;
        -webkit-text-fill-color: #0d1c32 !important;
    }

    div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] {
        background-color: #ffffff !important;
        border: 1px solid #cbd5e1 !important;
        box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08) !important;
    }

    div[data-testid="stTabs"] button[role="tab"][aria-selected="true"],
    div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] * {
        color: #0d1c32 !important;
        -webkit-text-fill-color: #0d1c32 !important;
        font-weight: 700 !important;
    }

    div[data-testid="stTabs"] div[data-baseweb="tab-highlight"],
    div[data-testid="stTabs"] div[data-baseweb="tab-border"] {
        display: none !important;
    }

    div[data-testid="stTabs"] div[role="tabpanel"] {
        padding-top: 1.35rem !important;
        animation: slideUpPanel 0.42s cubic-bezier(0.22, 1, 0.36, 1) both !important;
    }

    div[data-testid="stTabs"] div[data-testid="stTabs"] {
        background: #f8fafc !important;
        border: 1px solid #e2e8f0 !important;
        border-radius: 14px !important;
        padding: 1rem 1.2rem 1.35rem 1.2rem !important;
        box-shadow: none !important;
    }

    div[data-testid="stTabs"] div[data-testid="stTabs"] div[role="tablist"] {
        background-color: #e2e8f0 !important;
    }

    .fp-scroll-list {
        max-height: 210px;
        overflow-y: auto;
        border: 1px solid #e2e8f0;
        border-radius: 10px;
        background-color: #f8fafc;
        padding: 8px 12px;
        margin-bottom: 12px;
    }

    .fp-scroll-list::-webkit-scrollbar {
        width: 6px;
    }

    .fp-scroll-list::-webkit-scrollbar-thumb {
        background-color: #cbd5e1;
        border-radius: 999px;
    }

    .fp-scroll-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 10px;
        padding: 8px 6px;
        border-bottom: 1px solid #e2e8f0;
        font-size: 0.85rem;
        color: #0f172a;
    }

    .fp-scroll-row:last-child {
        border-bottom: none;
    }

    .fp-scroll-meta {
        font-size: 0.78rem;
        color: #475569;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------
# SELECTOR DE ZONA HORARIA + PERÍODO + BARRA LATERAL
# ---------------------------------------------------------
zona_actual_str = st.session_state.get("zona_horaria", ZONA_DEFECTO)
if zona_actual_str not in ZONAS_HORARIAS_DISPONIBLES:
    zona_actual_str = ZONA_DEFECTO

zona_elegida = st.sidebar.selectbox(
    "Zona horaria:",
    ZONAS_HORARIAS_DISPONIBLES,
    index=ZONAS_HORARIAS_DISPONIBLES.index(zona_actual_str),
    key="sb_zona_horaria",
)
if zona_elegida != st.session_state.get("zona_horaria"):
    st.session_state["zona_horaria"] = zona_elegida
    guardar_datos()

fecha_hoy = hoy_local()
hora_actual_str = datetime.now(obtener_zona_local()).strftime("%H:%M")
meses = [
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
]
anios_disp = list(range(2026, 2036))
idx_anio_def = anios_disp.index(fecha_hoy.year) if fecha_hoy.year in anios_disp else 0

top_c1, top_c2, top_c3 = st.columns([2, 1.3, 1.2])
with top_c1:
    mes_idx = st.selectbox(
        "Mes:",
        list(range(12)),
        index=fecha_hoy.month - 1,
        format_func=lambda i: meses[i],
        key="mes_principal_movil",
    )
with top_c2:
    anio_sel = st.selectbox("Año:", anios_disp, index=idx_anio_def, key="anio_principal_movil")
with top_c3:
    st.write("")
    if st.button("Salir", use_container_width=True):
        st.session_state["autenticado"] = False
        st.session_state["usuario_correo"] = ""
        st.rerun()

mes_numero = mes_idx + 1
mes_nombre = meses[mes_idx]

st.sidebar.title(st.session_state["usuario"])
st.sidebar.caption(st.session_state["usuario_correo"])
st.sidebar.caption(f"Zona: {zona_elegida} ({fecha_hoy.isoformat()} · {hora_actual_str})")
st.sidebar.markdown("---")

usuario_in = st.sidebar.text_input("Nombre visible:", value=st.session_state["usuario"])
ingreso_base = st.sidebar.number_input(
    "Ingreso mensual base ($):",
    min_value=0.0,
    value=float(st.session_state["ingreso_base"]),
    step=10.0,
)

# --- CONFIGURACIÓN DE IVA PERSONALIZABLE ---
iva_pct = st.sidebar.number_input(
    "Tarifa de IVA (%):",
    min_value=0.0,
    max_value=50.0,
    value=float(st.session_state.get("iva_pct", 15.0)),
    step=0.5,
    help="Ejemplo: Ecuador 15%, España 21% o 22%, México 16%, etc.",
)
tasa_iva = iva_pct / 100.0
etq_iva_col = f"IVA ({iva_pct:g}%)"

# --- CONFIGURACIÓN DE AHORRO MENSUAL PERSONALIZABLE ---
opciones_modo_ahorro = ["Monto fijo ($)", "Porcentaje (%)"]
modo_ahorro_actual = st.session_state.get("modo_ahorro", "Porcentaje (%)")
idx_modo_ahorro = opciones_modo_ahorro.index(modo_ahorro_actual) if modo_ahorro_actual in opciones_modo_ahorro else 1

modo_ahorro = st.sidebar.radio(
    "Definir ahorro mensual por:",
    opciones_modo_ahorro,
    index=idx_modo_ahorro,
)

if modo_ahorro == "Monto fijo ($)":
    ahorro_fijo_in = st.sidebar.number_input(
        "¿Cuánto deseas ahorrar al mes? ($):",
        min_value=0.0,
        max_value=max(0.0, float(ingreso_base)),
        value=min(float(st.session_state.get("ahorro_fijo_mensual", 60.0)), max(0.0, float(ingreso_base))),
        step=10.0,
    )
    porcentaje_gasto = (
        round(((ingreso_base - ahorro_fijo_in) / ingreso_base) * 100.0, 2)
        if ingreso_base > 0
        else 0.0
    )
    ahorro_base_mensual = ahorro_fijo_in
    limite_gasto_mensual = max(0.0, ingreso_base - ahorro_base_mensual)
else:
    porcentaje_gasto = st.sidebar.slider(
        "% Límite de gasto del ingreso base:",
        min_value=10,
        max_value=100,
        value=int(max(10, min(100, round(float(st.session_state.get("porcentaje_gasto", 80.0)))))),
        step=5,
    )
    limite_gasto_mensual = ingreso_base * (porcentaje_gasto / 100.0)
    ahorro_base_mensual = ingreso_base - limite_gasto_mensual
    ahorro_fijo_in = ahorro_base_mensual

extras_al_ahorro = st.sidebar.checkbox(
    "Enviar 100% de ingresos extras al ahorro",
    value=bool(st.session_state["extras_al_ahorro"]),
)

if (
    usuario_in != st.session_state["usuario"]
    or ingreso_base != st.session_state["ingreso_base"]
    or porcentaje_gasto != st.session_state["porcentaje_gasto"]
    or modo_ahorro != st.session_state.get("modo_ahorro")
    or ahorro_fijo_in != st.session_state.get("ahorro_fijo_mensual")
    or iva_pct != st.session_state.get("iva_pct")
    or extras_al_ahorro != st.session_state["extras_al_ahorro"]
):
    st.session_state["usuario"] = usuario_in.strip() or "Usuario"
    st.session_state["ingreso_base"] = ingreso_base
    st.session_state["porcentaje_gasto"] = porcentaje_gasto
    st.session_state["modo_ahorro"] = modo_ahorro
    st.session_state["ahorro_fijo_mensual"] = ahorro_fijo_in
    st.session_state["iva_pct"] = iva_pct
    st.session_state["extras_al_ahorro"] = extras_al_ahorro
    guardar_datos()

limite_gasto_quincenal = limite_gasto_mensual / 2.0

st.sidebar.markdown("---")
st.sidebar.caption(f"IVA activo: **{iva_pct:g}%**")
st.sidebar.caption(f"Tope gasto mensual: **${limite_gasto_mensual:,.2f}**")
st.sidebar.caption(f"Tope gasto quincenal: **${limite_gasto_quincenal:,.2f}**")
st.sidebar.caption(f"Ahorro base mensual: **${ahorro_base_mensual:,.2f}**")

st.sidebar.markdown("---")
st.sidebar.subheader("Respaldo de Datos")
json_backup = json.dumps(
    {
        "usuario": st.session_state["usuario"],
        "ingreso_base": st.session_state["ingreso_base"],
        "porcentaje_gasto": st.session_state["porcentaje_gasto"],
        "modo_ahorro": st.session_state["modo_ahorro"],
        "ahorro_fijo_mensual": st.session_state["ahorro_fijo_mensual"],
        "iva_pct": st.session_state["iva_pct"],
        "extras_al_ahorro": st.session_state["extras_al_ahorro"],
        "zona_horaria": st.session_state.get("zona_horaria", ZONA_DEFECTO),
        "tarjetas": st.session_state["tarjetas"],
        "gastos": st.session_state["gastos"],
        "ingresos": st.session_state["ingresos"],
        "prestamos": st.session_state["prestamos"],
    },
    ensure_ascii=False,
    indent=4,
)
st.sidebar.download_button(
    "Descargar Respaldo (.json)",
    data=json_backup,
    file_name=f"respaldo_finanzas_{mes_nombre.lower()}_{anio_sel}.json",
    mime="application/json",
    use_container_width=True,
)
archivo_subido = st.sidebar.file_uploader("Restaurar desde .json", type=["json"])
if archivo_subido is not None:
    try:
        datos_rest = json.load(archivo_subido)
        st.session_state["usuario"] = datos_rest.get("usuario", st.session_state["usuario"])
        st.session_state["ingreso_base"] = float(datos_rest.get("ingreso_base", 300.0))
        st.session_state["porcentaje_gasto"] = float(datos_rest.get("porcentaje_gasto", 80.0))
        st.session_state["modo_ahorro"] = str(datos_rest.get("modo_ahorro", "Porcentaje (%)"))
        st.session_state["ahorro_fijo_mensual"] = float(datos_rest.get("ahorro_fijo_mensual", 60.0))
        st.session_state["iva_pct"] = float(datos_rest.get("iva_pct", 15.0))
        st.session_state["extras_al_ahorro"] = bool(datos_rest.get("extras_al_ahorro", True))
        if datos_rest.get("zona_horaria") in ZONAS_HORARIAS_DISPONIBLES:
            st.session_state["zona_horaria"] = datos_rest["zona_horaria"]
        if isinstance(datos_rest.get("tarjetas"), list):
            st.session_state["tarjetas"] = datos_rest["tarjetas"]
        st.session_state["gastos"] = datos_rest.get("gastos", [])
        st.session_state["ingresos"] = datos_rest.get("ingresos", [])
        st.session_state["prestamos"] = datos_rest.get("prestamos", [])
        guardar_datos()
        st.sidebar.success("Datos restaurados.")
        st.rerun()
    except Exception:
        st.sidebar.error("Archivo JSON inválido.")


# ---------------------------------------------------------
# CÁLCULOS, PROYECCIÓN DE CUOTAS, RECURRENTES Y PRÉSTAMOS
# ---------------------------------------------------------
gastos_proyectados = []
total_gastos_mes = 0.0
total_iva_mes = 0.0
total_solca_mes = 0.0

for g in st.session_state["gastos"]:
    fecha_ini_str = g.get("fecha_inicio")
    if fecha_ini_str:
        try:
            f_ini = datetime.strptime(fecha_ini_str, "%Y-%m-%d").date()
        except Exception:
            f_ini = date(int(g.get("Año", anio_sel)), mes_numero, 1)

        meses_diff = (int(anio_sel) - f_ini.year) * 12 + (mes_numero - f_ini.month)
        cuota_ini = int(g.get("Cuota Actual", 1))
        cuota_tot = int(g.get("Cuotas Totales", 1))
        es_rec = bool(g.get("Recurrente", False))

        if es_rec:
            aplica = date(int(anio_sel), mes_numero, 1) >= date(f_ini.year, f_ini.month, 1) and (
                cuota_ini + meses_diff <= cuota_tot
            )
            cuota_vis = min(cuota_ini + max(0, meses_diff), cuota_tot)
            etiqueta_cuota = f"Recurrente ({cuota_vis}/{cuota_tot})"
        else:
            cuota_vis = cuota_ini + meses_diff
            aplica = 1 <= cuota_vis <= cuota_tot
            etiqueta_cuota = f"Cuota {cuota_vis} de {cuota_tot}"
    else:
        aplica = g.get("Mes") == mes_nombre and int(g.get("Año", anio_sel)) == int(anio_sel)
        cuota_vis = int(g.get("Cuota Actual", 1))
        cuota_tot = int(g.get("Cuotas Totales", 1))
        etiqueta_cuota = (
            f"Recurrente ({cuota_vis}/{cuota_tot})"
            if g.get("Recurrente")
            else f"Cuota {cuota_vis} de {cuota_tot}"
        )

    if aplica:
        cuota_pagar = float(g.get("Cuota a Pagar", 0.0))
        iva_item = extraer_iva_gasto(g)
        solca_item = float(g.get("SOLCA (0.5%)", 0.0))

        if not g.get("Recurrente") and int(g.get("Cuotas Totales", 1)) > 1:
            iva_mes_item = round(iva_item / int(g.get("Cuotas Totales", 1)), 2)
            solca_mes_item = round(solca_item / int(g.get("Cuotas Totales", 1)), 2)
        else:
            iva_mes_item = iva_item
            solca_mes_item = solca_item

        gastos_proyectados.append(
            {
                "id": g.get("id"),
                "Concepto": g.get("Concepto", ""),
                "Medio de Pago": g.get("Medio de Pago", ""),
                "Cuota Progreso": etiqueta_cuota,
                "Cuota Actual": cuota_vis,
                "Cuotas Totales": int(g.get("Cuotas Totales", 1)),
                "Subtotal": float(g.get("Subtotal", 0.0)),
                "IVA": iva_mes_item,
                etq_iva_col: iva_mes_item,
                "SOLCA (0.5%)": solca_mes_item,
                "Monto a Pagar": round(cuota_pagar, 2),
                "Cuota a Pagar": round(cuota_pagar, 2),
            }
        )
        total_gastos_mes += cuota_pagar
        total_iva_mes += iva_mes_item
        total_solca_mes += solca_mes_item

gastos_proyectados.sort(
    key=lambda item: (item["Cuotas Totales"], item["Monto a Pagar"]),
    reverse=True,
)

ingresos_mes = [
    i for i in st.session_state["ingresos"]
    if i.get("Mes") == mes_nombre and int(i.get("Año", anio_sel)) == int(anio_sel)
]
df_ingresos = pd.DataFrame(ingresos_mes)

ingresos_sueldo_reg = (
    float(df_ingresos[df_ingresos["Tipo"] == "Ingreso Base / Sueldo"]["Monto"].sum())
    if not df_ingresos.empty and "Tipo" in df_ingresos.columns
    else 0.0
)
extras_mes = (
    float(df_ingresos[df_ingresos["Tipo"] == "Trabajo Extra / Freelance"]["Monto"].sum())
    if not df_ingresos.empty and "Tipo" in df_ingresos.columns
    else 0.0
)
ingresos_registrados_mes = (
    float(df_ingresos["Monto"].sum())
    if not df_ingresos.empty and "Monto" in df_ingresos.columns
    else 0.0
)

total_ingresos_mes = (
    ingresos_registrados_mes
    if ingresos_sueldo_reg > 0
    else (ingreso_base + extras_mes)
)

disponible_mes = limite_gasto_mensual - total_gastos_mes
ahorro_proyectado_mes = ahorro_base_mensual + (extras_mes if extras_al_ahorro else 0.0)
balance_neto = total_ingresos_mes - total_gastos_mes

prestamos_por_cobrar = 0.0
prestamos_por_pagar = 0.0
for pr in st.session_state["prestamos"]:
    pend = max(0.0, float(pr.get("Monto_Total", 0.0)) - float(pr.get("Monto_Pagado", 0.0)))
    if not pr.get("Pagado") and pend > 0:
        if pr.get("Tipo") == "Yo presté (Por cobrar)":
            prestamos_por_cobrar += pend
        else:
            prestamos_por_pagar += pend

tarjetas_detalle = []
alerta_tarjeta = False
tarjetas_excedidas = []
for t in st.session_state["tarjetas"]:
    nombre_t = str(t.get("nombre", "")).strip()
    norm_t = normalizar_texto(nombre_t)
    consumo_t = sum(
        gp["Monto a Pagar"]
        for gp in gastos_proyectados
        if norm_t and norm_t in normalizar_texto(gp["Medio de Pago"])
    )
    max_pagar = float(t.get("maximo_pagar", 0.0))
    if max_pagar > 0 and consumo_t > max_pagar:
        alerta_tarjeta = True
        tarjetas_excedidas.append(f"{nombre_t} (${consumo_t:,.2f} / máx ${max_pagar:,.2f})")
    tarjetas_detalle.append(
        {
            "nombre": nombre_t,
            "dia_corte": int(t.get("dia_corte", 19)),
            "dia_pago": int(t.get("dia_pago", 10)),
            "maximo_pagar": round(max_pagar, 2),
            "dias_aviso": int(t.get("dias_aviso", 4)),
            "consumo_actual": round(consumo_t, 2),
        }
    )

avisos_5d, cuotas_finales_info = calcular_avisos_y_cuotas_finales(
    gastos_proyectados,
    st.session_state["tarjetas"],
    st.session_state["prestamos"],
    meses,
    fecha_hoy,
)

contexto_mes = {
    "usuario": st.session_state["usuario"],
    "mes_nombre": mes_nombre,
    "anio_sel": anio_sel,
    "ingreso_base": ingreso_base,
    "total_ingresos_mes": total_ingresos_mes,
    "total_gastos_mes": total_gastos_mes,
    "limite_gasto_mensual": limite_gasto_mensual,
    "limite_gasto_quincenal": limite_gasto_quincenal,
    "disponible_mes": disponible_mes,
    "balance_neto": balance_neto,
    "ahorro_proyectado_mes": ahorro_proyectado_mes,
    "extras_mes": extras_mes,
    "total_iva_mes": total_iva_mes,
    "total_solca_mes": total_solca_mes,
    "iva_pct": iva_pct,
    "prestamos_por_cobrar": prestamos_por_cobrar,
    "prestamos_por_pagar": prestamos_por_pagar,
    "tarjetas_detalle": tarjetas_detalle,
    "alerta_tarjeta": alerta_tarjeta,
}


# ---------------------------------------------------------
# AVISOS SUPERIORES Y BURBUJA COMPACTA DE CAPU
# ---------------------------------------------------------
if avisos_5d:
    st.warning("**Notificaciones de vencimiento:** " + " | ".join(avisos_5d))

if st.session_state["respuesta_capu"]:
    mensaje_burbuja = st.session_state["respuesta_capu"]
elif alerta_tarjeta:
    mensaje_burbuja = (
        f"¡Miau, {st.session_state['usuario']}! Alerta en {mes_nombre}: superaste el máximo a pagar en "
        f"{', '.join(tarjetas_excedidas)}."
    )
elif disponible_mes < 0:
    mensaje_burbuja = (
        f"¡Miau, {st.session_state['usuario']}! Ojo en {mes_nombre}: llevas ${total_gastos_mes:,.2f} "
        f"en gastos y superaste tu cupo mensual de ${limite_gasto_mensual:,.2f}."
    )
elif total_gastos_mes > 0 or extras_mes > 0:
    mensaje_burbuja = (
        f"¡Miau, {st.session_state['usuario']}! En {mes_nombre} llevas ${total_gastos_mes:,.2f} gastados, "
        f"te quedan ${disponible_mes:,.2f} del cupo y tu ahorro proyectado es ${ahorro_proyectado_mes:,.2f}."
    )
else:
    mensaje_burbuja = (
        f"¡Miau, {st.session_state['usuario']}! Aquí Capu vigilando {mes_nombre} {anio_sel}. "
        f"Tu cupo mensual es ${limite_gasto_mensual:,.2f} (${limite_gasto_quincenal:,.2f} por quincena)."
    )

gesto_activo = resolver_gesto_capu(
    st.session_state["consulta_capu"],
    disponible_mes,
    total_gastos_mes,
    total_ingresos_mes,
    alerta_tarjeta,
    st.session_state["gesto_gemini"],
)
mostrar_capu_burbuja(mensaje_burbuja, gesto_activo)


# ---------------------------------------------------------
# NAVEGACIÓN EN 3 PESTAÑAS PRINCIPALES (VISTAS SEPARADAS)
# ---------------------------------------------------------
tab_resumen, tab_gestion, tab_registros = st.tabs(
    [
        "Resumen General",
        "Gestión de Movimientos y Configuración",
        "Registros y Exportar",
    ]
)

# =========================================================
# PESTAÑA 1: RESUMEN GENERAL
# =========================================================
with tab_resumen:
    with st.form("form_pregunta_capu", clear_on_submit=False):
        col_p1, col_p2, col_p3 = st.columns([4, 1, 1])
        with col_p1:
            pregunta_in = st.text_input(
                "Consulta al asistente:",
                value=st.session_state["consulta_capu"],
                placeholder="Ej. ¿Cómo van mis tarjetas? ¿Cuánto me deben en préstamos?",
                label_visibility="collapsed",
            )
        with col_p2:
            btn_preguntar = st.form_submit_button("Preguntar", type="primary", use_container_width=True)
        with col_p3:
            btn_limpiar_q = st.form_submit_button("Limpiar", use_container_width=True)

    if btn_preguntar:
        st.session_state["consulta_capu"] = pregunta_in.strip()
        if st.session_state["consulta_capu"]:
            resp_txt, gesto_gem = responder_consulta_capu(
                st.session_state["consulta_capu"], contexto_mes
            )
            st.session_state["respuesta_capu"] = resp_txt
            st.session_state["gesto_gemini"] = gesto_gem
        else:
            st.session_state["respuesta_capu"] = ""
            st.session_state["gesto_gemini"] = ""
        st.rerun()

    if btn_limpiar_q:
        st.session_state["consulta_capu"] = ""
        st.session_state["respuesta_capu"] = ""
        st.session_state["gesto_gemini"] = ""
        st.rerun()

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.metric("Disponible Cupo Gasto", f"${disponible_mes:,.2f}", f"Quincenal: ${limite_gasto_quincenal:,.2f}")
    with k2:
        st.metric("Meta de Ahorro", f"${ahorro_proyectado_mes:,.2f}", f"Extras: ${extras_mes:,.2f}")
    with k3:
        st.metric(f"{etq_iva_col} del Mes", f"${total_iva_mes:,.2f}", f"SOLCA: ${total_solca_mes:,.2f}")
    with k4:
        st.metric(
            "Préstamos Pendientes",
            f"Cobrar: ${prestamos_por_cobrar:,.2f}",
            f"Pagar: ${prestamos_por_pagar:,.2f}",
        )

    if cuotas_finales_info:
        with st.expander("Progreso y cuota final de compras diferidas / recurrentes"):
            for item_c in cuotas_finales_info:
                st.markdown(f"- {item_c}")

    if os.path.exists("index.html"):
        with open("index.html", "r", encoding="utf-8") as f:
            plantilla = Template(f.read())

        fondo_uri_dash = cargar_fondo_inicio_uri()
        fondo_b64_dash = fondo_uri_dash.split(",", 1)[1] if "," in fondo_uri_dash else ""

        html_dashboard = plantilla.render(
            usuario=st.session_state["usuario"],
            mes_nombre=mes_nombre,
            anio=anio_sel,
            total_ingresos=total_ingresos_mes,
            total_gastos=total_gastos_mes,
            balance_neto=balance_neto,
            num_tarjetas=len(tarjetas_detalle),
            gastos=gastos_proyectados,
            tarjetas=tarjetas_detalle,
            fondo_capu_b64=fondo_b64_dash,
        )

        ajuste_tarjetas_inline = """
        <style>
        .fp-tarjetas-fila {
            display: flex !important;
            flex-wrap: wrap !important;
            gap: 16px !important;
            align-items: stretch !important;
            justify-content: flex-start !important;
        }
        .fp-tarjeta-compacta {
            flex: 0 1 320px !important;
            width: 320px !important;
            max-width: 100% !important;
            min-height: 155px !important;
            padding: 16px 18px !important;
            border-radius: 14px !important;
            box-sizing: border-box !important;
        }
        </style>
        <script>
        document.addEventListener("DOMContentLoaded", function() {
            const candidatos = Array.from(document.querySelectorAll("div")).filter(el => {
                const txt = el.textContent || "";
                return txt.includes("FinanzaPro") && txt.includes("Corte:") && txt.includes("Límite Pago:");
            });
            const tarjetas = candidatos.filter(el =>
                !candidatos.some(otro => otro !== el && el.contains(otro))
            );
            if (tarjetas.length > 0) {
                const contenedor = tarjetas[0].parentElement;
                if (contenedor) {
                    contenedor.classList.add("fp-tarjetas-fila");
                }
                tarjetas.forEach(t => t.classList.add("fp-tarjeta-compacta"));
            }
        });
        </script>
        """
        if "</body>" in html_dashboard:
            html_dashboard = html_dashboard.replace("</body>", f"{ajuste_tarjetas_inline}</body>", 1)
        else:
            html_dashboard = html_dashboard + ajuste_tarjetas_inline

        filas_tarjetas = max(1, (len(tarjetas_detalle) + 2) // 3)
        alto_dinamico = max(
            760,
            620 + len(gastos_proyectados) * 52 + filas_tarjetas * 185,
        )
        components.html(html_dashboard, height=alto_dinamico, scrolling=True)
    else:
        st.error("No se encontró `index.html` en la raíz del proyecto.")


# =========================================================
# PESTAÑA 2: GESTIÓN DE MOVIMIENTOS Y CONFIGURACIÓN
# =========================================================
with tab_gestion:
    st.markdown(
        """
        <div class="fp-glass-header">
            <h2 class="fp-glass-title">Gestión de Movimientos y Configuración</h2>
            <p class="fp-glass-subtitle">
                Registra gastos con desglose inteligente, ingresos, préstamos y parámetros de tarjetas.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    tab_gasto, tab_ingreso, tab_prestamos, tab_tarjetas = st.tabs(
        [
            "Registrar Gasto",
            "Registrar Ingreso / Extra",
            "Préstamos",
            "Configurar Tarjetas",
        ]
    )

    medios_opciones = [
        f"{t['nombre']} (Corte día {t['dia_corte']})"
        for t in st.session_state["tarjetas"]
    ] + [
        "Pago Recurrente Mensual",
        "Efectivo / Transferencia",
    ]

    with tab_gasto:
        if st.session_state.pop("limpiar_form_gasto", False):
            st.session_state["borrador_voz"] = None
            st.session_state["voz_frase_input"] = ""
            st.session_state["g_concepto"] = ""
            st.session_state["g_monto"] = 0.0
            st.session_state["g_ctot"] = 1

        etq_sumar_iva = f"Sumar IVA ({iva_pct:g}%)"
        opciones_iva = ["Sin IVA / Exento", "Ya incluye IVA", etq_sumar_iva]

        st.markdown("**Desglose inteligente con IA para rellenar los campos**")

        frase_voz = st.text_input(
            "Describe tu compra para que la IA desglose:",
            key="voz_frase_input",
            placeholder="Ej. hoy hice una compra de 45 dolares en Supermaxi a 3 meses con Pacificard",
        )
        if st.button("Desglosar con IA y rellenar campos", key="btn_interpretar_voz"):
            if frase_voz.strip():
                b_txt = interpretar_dictado_gasto(frase_voz, st.session_state["tarjetas"], meses, iva_pct)
                st.session_state["borrador_voz"] = b_txt
                st.session_state["g_concepto"] = b_txt["concepto"]
                st.session_state["g_monto"] = float(b_txt["monto"])
                st.session_state["g_ctot"] = int(b_txt["cuotas"])
                if b_txt["medio_pago"] in medios_opciones:
                    st.session_state["g_medio"] = b_txt["medio_pago"]
                st.session_state["g_iva"] = b_txt.get("iva", "Sin IVA / Exento")
                st.rerun()

        borrador = st.session_state.get("borrador_voz")
        if borrador:
            st.info(
                f"Desglose sugerido: **{borrador['concepto']}** | **${borrador['monto']:.2f}** | "
                f"**{borrador['cuotas']} cuota(s)** | **{borrador['medio_pago']}** | **{borrador.get('iva', 'Sin IVA / Exento')}**. "
                "Verifica y guarda abajo:"
            )

        if "g_concepto" not in st.session_state:
            st.session_state["g_concepto"] = ""

        concepto = st.text_input(
            "Concepto / Establecimiento:",
            placeholder="Ej. GanaVacaciones, Supermaxi, Gasolina, Netflix",
            key="g_concepto",
        )

        sug_cuota_tot = 1
        sug_cuota_act = 1
        sug_monto = 0.0
        sug_medio = None
        encontrado = False
        norm_c = normalizar_texto(concepto)

        if not borrador and norm_c and st.session_state["gastos"]:
            for prev in reversed(st.session_state["gastos"]):
                if normalizar_texto(prev.get("Concepto", "")) == norm_c:
                    encontrado = True
                    sug_cuota_tot = int(prev.get("Cuotas Totales", 1))
                    prev_act = int(prev.get("Cuota Actual", 1))
                    sug_cuota_act = min(prev_act + 1, sug_cuota_tot) if prev.get("Recurrente") else prev_act
                    sug_monto = float(prev.get("Monto Base", 0.0))
                    sug_medio = prev.get("Medio de Pago")
                    break

        if encontrado:
            st.info(f"Registro previo de **{concepto}** detectado: cuota sugerida **{sug_cuota_act}/{sug_cuota_tot}**.")

        if "g_monto" not in st.session_state:
            st.session_state["g_monto"] = float(sug_monto) if encontrado else 0.0
        if "g_medio" not in st.session_state or st.session_state["g_medio"] not in medios_opciones:
            st.session_state["g_medio"] = sug_medio if sug_medio in medios_opciones else medios_opciones[0]
        if "g_iva" not in st.session_state or st.session_state["g_iva"] not in opciones_iva:
            st.session_state["g_iva"] = "Sin IVA / Exento"

        c1, c2, c3 = st.columns(3)
        with c1:
            monto_base = st.number_input(
                "Monto ($):",
                min_value=0.0,
                step=0.01,
                key="g_monto",
            )
            medio_pago = st.selectbox("Medio de pago:", medios_opciones, key="g_medio")

            tarjeta_recurrente = ""
            if medio_pago == "Pago Recurrente Mensual":
                nombres_t = [t["nombre"] for t in st.session_state["tarjetas"]] + ["Débito / Cuenta"]
                tarjeta_recurrente = st.selectbox(
                    "Tarjeta / origen del pago recurrente:",
                    nombres_t,
                    key="g_tarj_rec",
                )

        with c2:
            es_efectivo = medio_pago == "Efectivo / Transferencia"
            es_recurrente = medio_pago == "Pago Recurrente Mensual"

            if "g_ctot" not in st.session_state:
                st.session_state["g_ctot"] = int(sug_cuota_tot) if encontrado else (40 if es_recurrente else 1)

            if es_efectivo:
                cuotas_totales = 1
                cuota_actual = 1
                st.caption("Pago directo (1 cuota).")
            else:
                cuotas_totales = st.number_input(
                    "Número total de cuotas:",
                    min_value=1,
                    max_value=120,
                    key="g_ctot",
                )
                cuota_actual = st.number_input(
                    "Cuota actual:",
                    min_value=1,
                    max_value=int(cuotas_totales),
                    value=min(int(sug_cuota_act), int(cuotas_totales)) if encontrado else 1,
                    key="g_cact",
                )
            proyectar_meses = st.checkbox(
                "Proyectar cuotas automáticamente en meses siguientes (1/3 -> 2/3 -> 3/3)",
                value=True,
                key="g_proy",
            )

        with c3:
            modo_iva = st.radio(
                f"{etq_iva_col}:",
                opciones_iva,
                key="g_iva",
            )
            aplica_solca = False
            if not es_efectivo:
                aplica_solca = st.checkbox("Aplicar 0.5% SOLCA", key="g_solca")
            interes_pct = st.number_input("Interés adicional (%):", min_value=0.0, value=0.0, step=0.5, key="g_int")

        if st.button("Guardar Gasto", type="primary", key="btn_gasto", use_container_width=True):
            if not concepto.strip() or monto_base <= 0:
                st.error("Ingresa un concepto y un monto mayor a $0.00.")
            else:
                if modo_iva == etq_sumar_iva:
                    subtotal = monto_base
                    iva = subtotal * tasa_iva
                    total_con_iva = subtotal + iva
                elif modo_iva == "Ya incluye IVA":
                    subtotal = monto_base / (1.0 + tasa_iva)
                    iva = monto_base - subtotal
                    total_con_iva = monto_base
                else:
                    subtotal = monto_base
                    iva = 0.0
                    total_con_iva = monto_base

                solca = (subtotal * 0.005) if aplica_solca else 0.0
                total_operacion = (total_con_iva + solca) * (1.0 + (interes_pct / 100.0))

                if es_efectivo or es_recurrente:
                    cuota_a_pagar = total_operacion
                else:
                    cuota_a_pagar = total_operacion / max(1, int(cuotas_totales))

                medio_final = (
                    f"{medio_pago} [{tarjeta_recurrente}]"
                    if (es_recurrente and tarjeta_recurrente)
                    else medio_pago
                )

                nuevo_gasto = {
                    "id": int(datetime.now(obtener_zona_local()).timestamp() * 1000),
                    "Mes": mes_nombre,
                    "Año": int(anio_sel),
                    "fecha_inicio": date(int(anio_sel), mes_numero, 1).strftime("%Y-%m-%d") if proyectar_meses else "",
                    "Concepto": concepto.strip(),
                    "Medio de Pago": medio_final,
                    "Recurrente": bool(es_recurrente),
                    "Cuota Actual": int(cuota_actual),
                    "Cuotas Totales": int(cuotas_totales),
                    "Monto Base": round(float(monto_base), 2),
                    "Subtotal": round(float(subtotal), 2),
                    "IVA": round(float(iva), 2),
                    "IVA_PCT": float(iva_pct),
                    "SOLCA (0.5%)": round(float(solca), 2),
                    "Cuota a Pagar": round(float(cuota_a_pagar), 2),
                }
                st.session_state["gastos"].append(nuevo_gasto)
                st.session_state["limpiar_form_gasto"] = True
                st.session_state["respuesta_capu"] = ""
                st.session_state["gesto_gemini"] = ""
                guardar_datos()
                st.rerun()

    with tab_ingreso:
        ci1, ci2, ci3 = st.columns(3)
        with ci1:
            fuente = st.text_input("Origen / Fuente:", placeholder="Ej. Sueldo, Video y fotografía, Empresa", key="i_fuente")
        with ci2:
            monto_ing = st.number_input("Monto ($):", min_value=0.0, value=0.0, step=10.0, key="i_monto")
        with ci3:
            tipo_ing = st.selectbox("Tipo:", ["Trabajo Extra / Freelance", "Ingreso Base / Sueldo"], key="i_tipo")

        fecha_ing = st.date_input("Fecha:", value=fecha_hoy, key="i_fecha")

        if st.button("Guardar Ingreso", type="primary", key="btn_ingreso", use_container_width=True):
            if not fuente.strip() or monto_ing <= 0:
                st.error("Ingresa una fuente y un monto mayor a $0.00.")
            else:
                nuevo_ing = {
                    "id": int(datetime.now(obtener_zona_local()).timestamp() * 1000),
                    "Mes": mes_nombre,
                    "Año": int(anio_sel),
                    "Fuente": fuente.strip(),
                    "Tipo": tipo_ing,
                    "Monto": round(float(monto_ing), 2),
                    "Fecha": fecha_ing.strftime("%Y-%m-%d"),
                }
                st.session_state["ingresos"].append(nuevo_ing)
                st.session_state["respuesta_capu"] = ""
                st.session_state["gesto_gemini"] = ""
                guardar_datos()
                st.rerun()

    with tab_prestamos:
        st.markdown("**Control de Préstamos (Recibidos y Otorgados)**")
        cp1, cp2, cp3 = st.columns(3)
        with cp1:
            p_tipo = st.selectbox(
                "Tipo de movimiento:",
                ["Yo presté (Por cobrar)", "Me prestaron (Por pagar)"],
                key="p_tipo",
            )
            p_persona = st.text_input(
                "Persona / Entidad:",
                placeholder="Ej. Carlos Pérez, Juan, Banco",
                key="p_persona",
            )
        with cp2:
            p_monto_tot = st.number_input(
                "Monto total del préstamo ($):",
                min_value=0.0,
                value=0.0,
                step=5.0,
                key="p_monto_tot",
            )
            p_monto_pagado = st.number_input(
                "Monto ya pagado / abonado ($):",
                min_value=0.0,
                value=0.0,
                step=5.0,
                key="p_monto_pagado",
            )
        with cp3:
            p_fecha = st.date_input("Fecha de pago / vencimiento:", value=fecha_hoy, key="p_fecha")
            p_dias_aviso = st.number_input(
                "Avisar (días antes):",
                min_value=0,
                max_value=30,
                value=4,
                key="p_dias_aviso",
                help="Ejemplo: si vence el 19 y pones 4, te avisará el 15.",
            )
            p_pagado_chk = st.checkbox("¿Ya está pagado por completo?", value=False, key="p_pagado_chk")
            p_nota = st.text_input("Nota / Detalle (opcional):", placeholder="Ej. Acordado pagar quincena", key="p_nota")

        if st.button("Guardar Préstamo", type="primary", key="btn_guardar_prestamo", use_container_width=True):
            if not p_persona.strip() or p_monto_tot <= 0:
                st.error("Ingresa el nombre de la persona/entidad y un monto mayor a $0.00.")
            else:
                abonado_real = p_monto_tot if p_pagado_chk else min(float(p_monto_pagado), float(p_monto_tot))
                esta_pagado = bool(p_pagado_chk or abonado_real >= p_monto_tot)
                nuevo_prestamo = {
                    "id": int(datetime.now(obtener_zona_local()).timestamp() * 1000),
                    "Tipo": p_tipo,
                    "Persona": p_persona.strip(),
                    "Monto_Total": round(float(p_monto_tot), 2),
                    "Monto_Pagado": round(float(abonado_real), 2),
                    "Saldo_Pendiente": round(max(0.0, float(p_monto_tot) - float(abonado_real)), 2),
                    "Pagado": esta_pagado,
                    "Fecha": p_fecha.strftime("%Y-%m-%d"),
                    "Dias_Aviso": int(p_dias_aviso),
                    "Nota": p_nota.strip(),
                }
                st.session_state["prestamos"].append(nuevo_prestamo)
                guardar_datos()
                st.success("Préstamo registrado correctamente.")
                st.rerun()

        st.markdown("---")
        if st.session_state["prestamos"]:
            filas_p_vis = []
            for pr in st.session_state["prestamos"]:
                m_tot = float(pr.get("Monto_Total", 0.0))
                m_pag = float(pr.get("Monto_Pagado", 0.0))
                m_pen = max(0.0, m_tot - m_pag)
                estado_txt = "Pagado" if (pr.get("Pagado") or m_pen <= 0.009) else "Pendiente"
                filas_p_vis.append(
                    {
                        "Tipo": pr.get("Tipo", ""),
                        "Persona": pr.get("Persona", ""),
                        "Monto Total ($)": round(m_tot, 2),
                        "Pagado ($)": round(m_pag, 2),
                        "Pendiente ($)": round(m_pen, 2),
                        "Estado": estado_txt,
                        "Fecha": pr.get("Fecha", ""),
                        "Aviso (días)": int(pr.get("Dias_Aviso", 4)),
                        "Nota": pr.get("Nota", ""),
                    }
                )
            st.dataframe(pd.DataFrame(filas_p_vis), use_container_width=True, hide_index=True)

            mapa_p = {}
            for idx, pr in enumerate(st.session_state["prestamos"]):
                m_tot = float(pr.get("Monto_Total", 0.0))
                m_pag = float(pr.get("Monto_Pagado", 0.0))
                m_pen = max(0.0, m_tot - m_pag)
                estado_txt = "Pagado" if (pr.get("Pagado") or m_pen <= 0.009) else f"Pendiente: ${m_pen:.2f}"
                etiqueta = f"#{idx + 1} | {pr.get('Tipo', '')} | {pr.get('Persona', '')} | Total: ${m_tot:.2f} | {estado_txt}"
                mapa_p[etiqueta] = pr["id"]
            sel_p_lbl = st.selectbox("Actualizar abono, estado o eliminar préstamo:", list(mapa_p.keys()), key="sel_edit_p")
            id_p = mapa_p[sel_p_lbl]
            pos_p = next((i for i, item in enumerate(st.session_state["prestamos"]) if item["id"] == id_p), None)

            if pos_p is not None:
                reg_p = st.session_state["prestamos"][pos_p]
                ep1, ep2, ep3 = st.columns([2, 1.5, 1.5])
                with ep1:
                    nuevo_abonado = st.number_input(
                        "Actualizar monto pagado ($):",
                        min_value=0.0,
                        max_value=float(reg_p["Monto_Total"]),
                        value=min(float(reg_p.get("Monto_Pagado", 0.0)), float(reg_p["Monto_Total"])),
                        step=1.0,
                        key="ed_p_abonado",
                    )
                with ep2:
                    marcar_pagado = st.checkbox(
                        "Marcar como Pagado",
                        value=bool(reg_p.get("Pagado", False)),
                        key="ed_p_pagado",
                    )
                with ep3:
                    st.write("")
                    bp1, bp2 = st.columns(2)
                    with bp1:
                        if st.button("Actualizar", key="btn_upd_p", use_container_width=True):
                            ab_final = float(reg_p["Monto_Total"]) if marcar_pagado else float(nuevo_abonado)
                            st.session_state["prestamos"][pos_p]["Monto_Pagado"] = round(ab_final, 2)
                            st.session_state["prestamos"][pos_p]["Saldo_Pendiente"] = round(
                                max(0.0, float(reg_p["Monto_Total"]) - ab_final), 2
                            )
                            st.session_state["prestamos"][pos_p]["Pagado"] = bool(
                                marcar_pagado or ab_final >= float(reg_p["Monto_Total"])
                            )
                            guardar_datos()
                            st.rerun()
                    with bp2:
                        if st.button("Eliminar", key="btn_del_p", use_container_width=True):
                            st.session_state["prestamos"].pop(pos_p)
                            guardar_datos()
                            st.rerun()
        else:
            st.caption("Aún no tienes préstamos registrados.")

    with tab_tarjetas:
        st.markdown("**Tarjetas de Crédito (Nombre, Corte, Pago, Máximo y Días de Aviso)**")
        num_t = st.number_input(
            "Cantidad de tarjetas configuradas:",
            min_value=1,
            max_value=10,
            value=max(1, len(st.session_state["tarjetas"])),
            key="num_tarjetas_cfg",
        )

        nuevas_tarjetas = []
        for idx in range(int(num_t)):
            actual = (
                st.session_state["tarjetas"][idx]
                if idx < len(st.session_state["tarjetas"])
                else {
                    "nombre": f"Tarjeta {idx + 1}",
                    "dia_corte": 19,
                    "dia_pago": 10,
                    "maximo_pagar": 300.0,
                    "dias_aviso": 4,
                }
            )
            st.markdown(f"**Tarjeta #{idx + 1}**")
            ct1, ct2, ct3, ct4, ct5 = st.columns([2, 1, 1, 1.3, 1.2])
            with ct1:
                t_nom = st.text_input("Nombre:", value=actual.get("nombre", f"Tarjeta {idx + 1}"), key=f"t_nom_{idx}")
            with ct2:
                t_cor = st.number_input("Día de corte:", min_value=1, max_value=31, value=int(actual.get("dia_corte", 19)), key=f"t_cor_{idx}")
            with ct3:
                t_pag = st.number_input("Día límite pago:", min_value=1, max_value=31, value=int(actual.get("dia_pago", 10)), key=f"t_pag_{idx}")
            with ct4:
                t_max = st.number_input(
                    "Máximo a pagar ($):",
                    min_value=0.0,
                    value=float(actual.get("maximo_pagar", 300.0)),
                    step=10.0,
                    key=f"t_max_{idx}",
                )
            with ct5:
                t_aviso = st.number_input(
                    "Avisar (días antes):",
                    min_value=0,
                    max_value=15,
                    value=int(actual.get("dias_aviso", 4)),
                    key=f"t_aviso_{idx}",
                    help="Ejemplo: si el corte es el 19 y pones 4, te avisará el 15.",
                )
            nuevas_tarjetas.append(
                {
                    "nombre": t_nom.strip() or f"Tarjeta {idx + 1}",
                    "dia_corte": int(t_cor),
                    "dia_pago": int(t_pag),
                    "maximo_pagar": round(float(t_max), 2),
                    "dias_aviso": int(t_aviso),
                }
            )

        if st.button("Guardar Tarjetas", type="primary", key="btn_save_tarjetas", use_container_width=True):
            st.session_state["tarjetas"] = nuevas_tarjetas
            guardar_datos()
            st.success("Tarjetas y días de aviso actualizados en FinanzaPro.")
            st.rerun()

        if st.session_state["tarjetas"]:
            st.markdown("---")
            st.caption(
                "Descarga el archivo `.ics` y ábrelo en tu celular para que **Google Calendar** o **Apple Calendar** "
                "te notifiquen **todos los meses automáticamente** (sin contraseñas ni permisos)."
            )
            ics_bytes = generar_archivo_ics_recordatorios(
                st.session_state["tarjetas"],
                st.session_state["prestamos"],
                int(anio_sel),
                mes_numero,
            )
            st.download_button(
                label="Descargar Recordatorios Mensuales (.ics) para Google / Apple Calendar",
                data=ics_bytes,
                file_name=f"FinanzaPro_recordatorios_{mes_nombre.lower()}_{anio_sel}.ics",
                mime="text/calendar",
                use_container_width=True,
            )


# =========================================================
# PESTAÑA 3: REGISTROS Y EXPORTAR (EDICIÓN Y DESCARGAS)
# =========================================================
with tab_registros:
    st.markdown(
        """
        <div id="seccion-editar-exportar" class="fp-glass-header">
            <h2 class="fp-glass-title">Registros y Exportar</h2>
            <p class="fp-glass-subtitle">
                Edita o elimina tus movimientos registrados y descarga tus reportes mensuales en Excel o PDF.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    e1, e2 = st.columns(2)

    with e1:
        st.markdown("**Gastos registrados**")
        if st.session_state["gastos"]:
            items_g_html = "".join(
                f'<div class="fp-scroll-row">'
                f'<span><strong>{g["Concepto"]}</strong> <span class="fp-scroll-meta">({g["Cuota Actual"]}/{g["Cuotas Totales"]} · {g["Medio de Pago"]})</span></span>'
                f'<span><strong>${g["Cuota a Pagar"]:.2f}</strong></span>'
                f'</div>'
                for g in st.session_state["gastos"]
            )
            st.markdown(f'<div class="fp-scroll-list">{items_g_html}</div>', unsafe_allow_html=True)

            mapa_g = {
                f"#{idx + 1} | {g['Concepto']} | ${g['Cuota a Pagar']:.2f} ({g['Cuota Actual']}/{g['Cuotas Totales']})": g["id"]
                for idx, g in enumerate(st.session_state["gastos"])
            }
            sel_g_label = st.selectbox("Selecciona un gasto:", list(mapa_g.keys()), key="sel_edit_g")
            id_g = mapa_g[sel_g_label]
            pos_real = next((i for i, item in enumerate(st.session_state["gastos"]) if item["id"] == id_g), None)

            if pos_real is not None:
                reg_g = st.session_state["gastos"][pos_real]
                n_conc = st.text_input("Concepto:", value=reg_g["Concepto"], key="ed_g_conc")
                n_pagar = st.number_input("Cuota a pagar ($):", min_value=0.0, value=float(reg_g["Cuota a Pagar"]), step=0.01, key="ed_g_pagar")
                c_a, c_b = st.columns(2)
                with c_b:
                    n_ctot = st.number_input("Cuotas totales:", min_value=1, max_value=120, value=int(reg_g["Cuotas Totales"]), key="ed_g_ct")
                with c_a:
                    n_cact = st.number_input(
                        "Cuota actual:",
                        min_value=1,
                        max_value=int(n_ctot),
                        value=min(int(reg_g["Cuota Actual"]), int(n_ctot)),
                        key="ed_g_ca",
                    )

                b_upd, b_del = st.columns(2)
                with b_upd:
                    if st.button("Guardar cambio", key="btn_upd_g", use_container_width=True):
                        st.session_state["gastos"][pos_real]["Concepto"] = n_conc.strip() or reg_g["Concepto"]
                        st.session_state["gastos"][pos_real]["Cuota a Pagar"] = round(float(n_pagar), 2)
                        st.session_state["gastos"][pos_real]["Cuota Actual"] = min(int(n_cact), int(n_ctot))
                        st.session_state["gastos"][pos_real]["Cuotas Totales"] = int(n_ctot)
                        guardar_datos()
                        st.rerun()
                with b_del:
                    if st.button("Eliminar gasto", key="btn_del_g", use_container_width=True):
                        st.session_state["gastos"].pop(pos_real)
                        guardar_datos()
                        st.rerun()
        else:
            st.caption("Sin gastos registrados todavía.")

    with e2:
        st.markdown("**Ingresos registrados**")
        if st.session_state["ingresos"]:
            items_i_html = "".join(
                f'<div class="fp-scroll-row">'
                f'<span><strong>{i["Fuente"]}</strong> <span class="fp-scroll-meta">({i["Tipo"]} · {i["Fecha"]})</span></span>'
                f'<span><strong>${i["Monto"]:.2f}</strong></span>'
                f'</div>'
                for i in st.session_state["ingresos"]
            )
            st.markdown(f'<div class="fp-scroll-list">{items_i_html}</div>', unsafe_allow_html=True)

            mapa_i = {
                f"#{idx + 1} | {i['Fuente']} | ${i['Monto']:.2f} ({i['Fecha']})": i["id"]
                for idx, i in enumerate(st.session_state["ingresos"])
            }
            sel_i_label = st.selectbox("Selecciona un ingreso:", list(mapa_i.keys()), key="sel_edit_i")
            id_i = mapa_i[sel_i_label]
            pos_i = next((k for k, item in enumerate(st.session_state["ingresos"]) if item["id"] == id_i), None)

            if pos_i is not None:
                reg_i = st.session_state["ingresos"][pos_i]
                n_fuen = st.text_input("Fuente:", value=reg_i["Fuente"], key="ed_i_fuen")
                n_mont = st.number_input("Monto ($):", min_value=0.0, value=float(reg_i["Monto"]), step=0.01, key="ed_i_mont")

                bi_upd, bi_del = st.columns(2)
                with bi_upd:
                    if st.button("Guardar ingreso", key="btn_upd_i", use_container_width=True):
                        st.session_state["ingresos"][pos_i]["Fuente"] = n_fuen.strip() or reg_i["Fuente"]
                        st.session_state["ingresos"][pos_i]["Monto"] = round(float(n_mont), 2)
                        guardar_datos()
                        st.rerun()
                with bi_del:
                    if st.button("Eliminar ingreso", key="btn_del_i", use_container_width=True):
                        st.session_state["ingresos"].pop(pos_i)
                        guardar_datos()
                        st.rerun()
        else:
            st.caption("Sin ingresos registrados todavía.")

    st.markdown("---")
    st.markdown("**Exportar Reportes del Período**")
    ex1, ex2 = st.columns(2)

    cols_export_gastos = [
        "Concepto", "Medio de Pago", "Cuota Progreso",
        "Subtotal", etq_iva_col, "SOLCA (0.5%)", "Monto a Pagar",
    ]

    with ex1:
        buf_xlsx = io.BytesIO()
        hojas_usadas = set()
        with pd.ExcelWriter(buf_xlsx, engine="openpyxl") as writer:
            df_res = pd.DataFrame(
                [
                    {
                        "Usuario": st.session_state["usuario"],
                        "Mes": mes_nombre,
                        "Año": int(anio_sel),
                        "Total_Ingresos": round(total_ingresos_mes, 2),
                        "Gastos_Mes": round(total_gastos_mes, 2),
                        "Balance_Neto": round(balance_neto, 2),
                        "Limite_Gasto": round(limite_gasto_mensual, 2),
                        "Disponible_Cupo": round(disponible_mes, 2),
                        "Ahorro_Proyectado": round(ahorro_proyectado_mes, 2),
                        f"IVA_{iva_pct:g}": round(total_iva_mes, 2),
                        "SOLCA_05": round(total_solca_mes, 2),
                        "Prestamos_Por_Cobrar": round(prestamos_por_cobrar, 2),
                        "Prestamos_Por_Pagar": round(prestamos_por_pagar, 2),
                    }
                ]
            )
            df_res.to_excel(writer, sheet_name=nombre_hoja_excel("Resumen", hojas_usadas), index=False)

            if tarjetas_detalle:
                pd.DataFrame(tarjetas_detalle).to_excel(
                    writer, sheet_name=nombre_hoja_excel("Tarjetas", hojas_usadas), index=False
                )

            if gastos_proyectados:
                df_g_all = pd.DataFrame(gastos_proyectados)[cols_export_gastos]
                df_g_all.to_excel(
                    writer, sheet_name=nombre_hoja_excel("Gastos_Mes", hojas_usadas), index=False
                )

                indices_asignados = set()
                for t in tarjetas_detalle:
                    norm_t = normalizar_texto(t["nombre"])
                    filas_t = [
                        gp for idx_gp, gp in enumerate(gastos_proyectados)
                        if norm_t and norm_t in normalizar_texto(gp["Medio de Pago"])
                    ]
                    for idx_gp, gp in enumerate(gastos_proyectados):
                        if norm_t and norm_t in normalizar_texto(gp["Medio de Pago"]):
                            indices_asignados.add(idx_gp)
                    if filas_t:
                        pd.DataFrame(filas_t)[cols_export_gastos].to_excel(
                            writer,
                            sheet_name=nombre_hoja_excel(t["nombre"], hojas_usadas),
                            index=False,
                        )

                filas_otros = [
                    gp for idx_gp, gp in enumerate(gastos_proyectados)
                    if idx_gp not in indices_asignados
                ]
                if filas_otros:
                    pd.DataFrame(filas_otros)[cols_export_gastos].to_excel(
                        writer,
                        sheet_name=nombre_hoja_excel("Efectivo_y_Otros", hojas_usadas),
                        index=False,
                    )

            if not df_ingresos.empty:
                df_ingresos.to_excel(
                    writer, sheet_name=nombre_hoja_excel("Ingresos_Mes", hojas_usadas), index=False
                )

            if st.session_state["prestamos"]:
                pd.DataFrame(st.session_state["prestamos"]).to_excel(
                    writer, sheet_name=nombre_hoja_excel("Prestamos", hojas_usadas), index=False
                )

        st.download_button(
            label="Descargar Reporte Excel (.xlsx)",
            data=buf_xlsx.getvalue(),
            file_name=f"FinanzaPro_{mes_nombre.lower()}_{anio_sel}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )

    with ex2:
        pdf_bytes = generar_pdf_reporte(
            usuario=st.session_state["usuario"],
            mes_nombre=mes_nombre,
            anio_sel=int(anio_sel),
            total_ingresos_mes=total_ingresos_mes,
            total_gastos_mes=total_gastos_mes,
            balance_neto=balance_neto,
            limite_gasto_mensual=limite_gasto_mensual,
            disponible_mes=disponible_mes,
            ahorro_proyectado_mes=ahorro_proyectado_mes,
            total_iva_mes=total_iva_mes,
            total_solca_mes=total_solca_mes,
            iva_pct=iva_pct,
            tarjetas_detalle=tarjetas_detalle,
            gastos_proyectados=gastos_proyectados,
            prestamos_lista=st.session_state["prestamos"],
        )
        st.download_button(
            label="Descargar Reporte PDF (.pdf)",
            data=pdf_bytes,
            file_name=f"FinanzaPro_{mes_nombre.lower()}_{anio_sel}.pdf",
            mime="application/pdf",
            use_container_width=True,
        )

# Script para deslizamiento suave y animación hacia arriba al cambiar de pestaña
components.html(
    """
    <script>
    (function() {
        const doc = window.parent.document;

        function animarPaneles() {
            const tabs = doc.querySelectorAll('div[data-testid="stTabs"] button[role="tab"]');
            tabs.forEach((tab) => {
                if (!tab.dataset.fpBound) {
                    tab.dataset.fpBound = "1";
                    tab.addEventListener("click", () => {
                        setTimeout(() => {
                            const paneles = doc.querySelectorAll('div[data-testid="stTabs"] div[role="tabpanel"]');
                            paneles.forEach((p) => {
                                if (!p.hidden) {
                                    p.style.animation = "none";
                                    void p.offsetWidth;
                                    p.style.animation = "slideUpPanel 0.42s cubic-bezier(0.22, 1, 0.36, 1) both";
                                }
                            });
                        }, 40);
                    });
                }
            });
        }

        animarPaneles();
        setTimeout(animarPaneles, 350);
    })();
    </script>
    """,
    height=0,
)
